import io
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any

import pytest

from susqali.adapters.susq.budget import ReadBudget
from susqali.adapters.susq.cancel_transport import (
    CancellationTransportError,
    TournamentCancellationTransport,
)
from susqali.domain.values import Identifier
from susqali.execution.cancellation import CancellationError, dispatch_known_cancellation
from susqali.execution.dispatch import SubmissionResponse
from susqali.execution.intent_store import DurableIntent, IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.susq_orders import PreparedHttpRequest, build_cancel_order_request
from susqali.operations.secrets import ApiCredential
from susqali.storage.source import exact_json
from tests.contract.test_susq_account import UUID
from tests.integration.test_atomic_cash_admission import AT, admit, prepare
from tests.unit.test_tournament_transport import Reply


def opened(path: Path) -> tuple[SQLiteIntentStore, DurableIntent]:
    store, account = prepare(path)
    saved = admit(store, account)
    saved = store.claim_submission(saved.state.order_id, at=AT, expected_revision=saved.revision)
    return store, store.event(
        saved.state.order_id,
        Identifier("ack"),
        OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
        at=AT,
        expected_revision=saved.revision,
    )


def allow(*args: object) -> None:
    """Synthetic authorization only."""


def receipt(saved: DurableIntent) -> bytes:
    assert saved.command.tournament_id is not None
    return exact_json(
        {"orderId": 1, "tournamentId": saved.command.tournament_id.value, "message": "private"}
    ).encode()


@pytest.mark.parametrize("partial", [False, True])
def test_cancellation_claim_precedes_delete_and_receipt_does_not_release_money(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, partial: bool
) -> None:
    store, saved = opened(tmp_path / "state.sqlite3")
    if partial:
        from susqali.domain.values import Quantity

        saved = store.event(
            saved.state.order_id,
            Identifier("partial"),
            OrderEvent(
                OrderEventKind.PARTIAL_FILL,
                fill_quantity=Quantity(1),
                fill_id=Identifier("partial-fill"),
            ),
            at=AT,
            expected_revision=saved.revision,
        )
    assert saved.command.tournament_id is not None
    monkeypatch.setattr(
        "susqali.adapters.susq.cancel_transport.read_budget", lambda _: ReadBudget(clock=lambda: 1)
    )
    calls = 0

    def authorize() -> bool:
        current = store.latest(saved.state.order_id)
        return current is not None and current.state.status is OrderStatus.CANCEL_REQUESTED

    def send(request: Any, *, timeout: int) -> Reply:
        nonlocal calls
        assert authorize() and timeout == 10
        assert request.full_url == "https://sig.thesuper.market/api/v1/orders/1"
        assert request.get_method() == "DELETE" and request.data is None
        calls += 1
        return Reply(receipt(saved))

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=send))
    transport = TournamentCancellationTransport(
        ApiCredential("synthetic"), Identifier("1"), saved.command.tournament_id, authorize
    )
    result = dispatch_known_cancellation(
        store, saved.state.order_id, gate=allow, send=transport, clock=lambda: AT
    )
    assert calls == 1 and result.state.status is OrderStatus.UNKNOWN
    assert result.cancellation_receipt is not None
    assert result.cash_admission == saved.cash_admission
    assert "private" not in store.path.read_bytes().decode(errors="ignore")
    with pytest.raises(CancellationError, match="known_order_required"):
        dispatch_known_cancellation(
            store, saved.state.order_id, gate=allow, send=transport, clock=lambda: AT
        )
    assert calls == 1


@pytest.mark.parametrize("fault", ["http", "timeout", "schema", "identity", "type", "large"])
def test_cancellation_ambiguity_never_retries_or_releases_holds(tmp_path: Path, fault: str) -> None:
    store, saved = opened(tmp_path / "state.sqlite3")
    calls = 0

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        nonlocal calls
        calls += 1
        if fault == "timeout":
            raise OSError("private credentials")
        body = receipt(saved)
        if fault == "schema":
            body = b"{}"
        elif fault == "identity":
            body = body.replace(b'"orderId":1', b'"orderId":2')
        elif fault == "large":
            body = b"x" * 5_000_001
        return SubmissionResponse(
            409 if fault == "http" else True if fault == "type" else 200, body
        )

    with pytest.raises(CancellationError, match="requires_reconciliation"):
        dispatch_known_cancellation(
            store, saved.state.order_id, gate=allow, send=send, clock=lambda: AT
        )
    latest = store.latest(saved.state.order_id)
    assert latest is not None and latest.state.status is OrderStatus.UNKNOWN
    assert latest.cash_admission == saved.cash_admission and calls == 1


@pytest.mark.parametrize("when", ["before", "after"])
def test_cancellation_gate_denial_never_sends(tmp_path: Path, when: str) -> None:
    store, saved = opened(tmp_path / "state.sqlite3")

    def gate(current: DurableIntent, at: Any) -> None:
        if when == "before" or current.state.status is OrderStatus.CANCEL_REQUESTED:
            raise RuntimeError("private gate reason")

    with pytest.raises(CancellationError):
        dispatch_known_cancellation(
            store,
            saved.state.order_id,
            gate=gate,
            send=lambda _: pytest.fail("must not send"),
            clock=lambda: AT,
        )
    latest = store.latest(saved.state.order_id)
    assert latest is not None
    assert latest.state.status is (
        OrderStatus.ACKNOWLEDGED if when == "before" else OrderStatus.UNKNOWN
    )
    assert latest.cash_admission == saved.cash_admission


def test_two_cancellation_callers_only_one_can_send(tmp_path: Path) -> None:
    store, saved = opened(tmp_path / "state.sqlite3")
    barrier = Barrier(2)
    sends: list[PreparedHttpRequest] = []

    def gate(current: DurableIntent, at: Any) -> None:
        if current.state.status is OrderStatus.ACKNOWLEDGED:
            barrier.wait(timeout=10)

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        sends.append(request)
        return SubmissionResponse(200, receipt(saved))

    def attempt() -> bool:
        try:
            dispatch_known_cancellation(
                SQLiteIntentStore(store.path),
                saved.state.order_id,
                gate=gate,
                send=send,
                clock=lambda: AT,
            )
            return True
        except (IntentStoreError, CancellationError):
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(results) == [False, True] and len(sends) == 1


def test_process_death_retains_inflight_cancellation_and_restart_never_resends(
    tmp_path: Path,
) -> None:
    store, saved = opened(tmp_path / "state.sqlite3")

    def crash(request: PreparedHttpRequest) -> SubmissionResponse:
        raise SystemExit(9)

    with pytest.raises(SystemExit):
        dispatch_known_cancellation(
            store, saved.state.order_id, gate=allow, send=crash, clock=lambda: AT
        )
    restarted = SQLiteIntentStore(store.path)
    result = restarted.recover_inflight(saved.state.order_id, Identifier("restart"), at=AT)
    assert result.state.status is OrderStatus.UNKNOWN
    assert result.cash_admission == saved.cash_admission


def test_fill_between_cancel_claim_and_send_prevents_delete(tmp_path: Path) -> None:
    store, saved = opened(tmp_path / "state.sqlite3")

    def gate(current: DurableIntent, at: Any) -> None:
        if current.state.status is OrderStatus.CANCEL_REQUESTED:
            store.event(
                current.state.order_id,
                Identifier("concurrent-fill"),
                OrderEvent(
                    OrderEventKind.FILL,
                    fill_quantity=current.command.quantity,
                    fill_id=Identifier("fill-one"),
                ),
                at=AT,
                expected_revision=current.revision,
            )

    with pytest.raises(CancellationError):
        dispatch_known_cancellation(
            store,
            saved.state.order_id,
            gate=gate,
            send=lambda _: pytest.fail("already filled"),
            clock=lambda: AT,
        )
    current = store.latest(saved.state.order_id)
    assert current is not None and current.state.status is OrderStatus.FILLED


@pytest.mark.parametrize("fault", ["target", "scope", "request", "budget", "deny", "exception"])
def test_cancel_transport_preflight_cannot_open_network(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    budget = ReadBudget(clock=lambda: 1)
    if fault == "budget":
        for _ in range(80):
            assert budget.try_reserve()
    monkeypatch.setattr("susqali.adapters.susq.cancel_transport.read_budget", lambda _: budget)
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: pytest.fail("must not open"))

    def authorize() -> bool:
        if fault == "exception":
            raise RuntimeError("private")
        return fault != "deny"

    transport = TournamentCancellationTransport(
        ApiCredential("synthetic"),
        Identifier("0" if fault == "target" else "1"),
        Identifier("global" if fault == "scope" else UUID),
        authorize,
    )
    request = build_cancel_order_request(Identifier("2" if fault == "request" else "1"))
    with pytest.raises(CancellationTransportError, match="preflight_failed"):
        transport(request)


@pytest.mark.parametrize("fault", ["http", "timeout", "large"])
def test_cancel_transport_uncertain_outcomes_remain_private(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    budget = ReadBudget(clock=lambda: 1)
    monkeypatch.setattr("susqali.adapters.susq.cancel_transport.read_budget", lambda _: budget)
    private = io.BytesIO(b"private credentials")

    def send(request: Any, *, timeout: int) -> Reply:
        if fault == "http":
            raise urllib.error.HTTPError(request.full_url, 429, "private", Message(), private)
        if fault == "timeout":
            raise OSError("private")
        return Reply(b"x" * 5_000_001)

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=send))
    transport = TournamentCancellationTransport(
        ApiCredential("synthetic"), Identifier("1"), Identifier(UUID), lambda: True
    )
    if fault == "http":
        result = transport(build_cancel_order_request(Identifier("1")))
        assert result.status == 429 and result.body == b"" and private.closed
        assert not budget.try_reserve()
    else:
        with pytest.raises(CancellationTransportError, match="cancellation_") as caught:
            transport(build_cancel_order_request(Identifier("1")))
        assert "private" not in str(caught.value)
