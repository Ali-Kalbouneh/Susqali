from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.budget import ReadBudget
from susqali.adapters.susq.order_transport import TournamentOrderTransport
from susqali.adapters.susq.readonly import _load
from susqali.domain.values import Identifier
from susqali.execution.dispatch import (
    SubmissionError,
    SubmissionResponse,
    dispatch_reserved_submission,
)
from susqali.execution.intent_store import DurableIntent, IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.recovery import recover_known_order
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore
from susqali.execution.susq_orders import PreparedHttpRequest
from susqali.operations.secrets import ApiCredential
from susqali.storage.source import exact_json
from tests.contract.test_susq_receipts import response
from tests.integration.test_atomic_cash_admission import AT, admit, prepare
from tests.integration.test_durable_order_recovery import CHECKED, WitnessReader
from tests.unit.test_purchase_ledger import OBSERVED, seed
from tests.unit.test_tournament_transport import Reply


def allow(*args: object) -> None:
    """Simulation only; no production authorization is implied."""


def test_coordinator_uses_bound_http_transport_after_durable_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    monkeypatch.setattr(
        "susqali.adapters.susq.order_transport.read_budget", lambda _: ReadBudget(clock=lambda: 1)
    )
    calls = 0

    def authorize() -> bool:
        current = store.latest(saved.state.order_id)
        return current is not None and current.state.status is OrderStatus.SUBMITTED

    def open_request(request: Any, *, timeout: int) -> Reply:
        nonlocal calls
        assert authorize() and request.get_method() == "POST"
        assert request.full_url == "https://sig.thesuper.market/api/v1/orders"
        calls += 1
        return Reply(exact_json(response()).encode())

    monkeypatch.setattr(
        "urllib.request.build_opener", lambda *_: SimpleNamespace(open=open_request)
    )
    transport = TournamentOrderTransport(
        ApiCredential("synthetic-http"), saved.command, authorize, clock=lambda: AT
    )
    result = dispatch_reserved_submission(
        store, saved.state.order_id, gate=allow, send=transport, clock=lambda: AT
    )
    assert calls == 1 and result.state.status is OrderStatus.UNKNOWN
    assert result.placement_receipt is not None and result.cash_admission == saved.cash_admission


def test_claim_is_committed_before_transport_and_receipt_requires_reconciliation(
    tmp_path: Path,
) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    calls: list[PreparedHttpRequest] = []

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        current = SQLiteIntentStore(store.path).latest(saved.state.order_id)
        assert current is not None and current.state.status is OrderStatus.SUBMITTED
        calls.append(request)
        return SubmissionResponse(200, exact_json(response()).encode())

    result = dispatch_reserved_submission(
        store, saved.state.order_id, gate=allow, send=send, clock=lambda: AT
    )
    assert len(calls) == 1 and calls[0].path == "/orders"
    assert result.state.status is OrderStatus.UNKNOWN
    assert result.placement_receipt is not None and result.state.venue_order_id == Identifier("1")
    assert result.cash_admission == saved.cash_admission
    with pytest.raises(SubmissionError, match="reserved_intent_required"):
        dispatch_reserved_submission(
            store, saved.state.order_id, gate=allow, send=send, clock=lambda: AT
        )
    assert len(calls) == 1

    class SubmittedReader(WitnessReader):
        def __init__(self) -> None:
            super().__init__()
            self.pages[0]["data"][0]["filledAt"] = AT.isoformat()

        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            result = super().get_order(*args, **kwargs)
            if kwargs.get("fills"):
                return result
            row = _load(result.body)
            assert isinstance(row, dict)
            row["createdAt"] = AT.isoformat()
            return PublicResponse(result.status, exact_json(row).encode())

    recovered = recover_known_order(
        store,
        SubmittedReader(),
        saved.state.order_id,
        Identifier("recover"),
        clock=lambda: CHECKED,
    )
    assert recovered.intent.state.status is OrderStatus.PARTIALLY_FILLED
    assert recovered.intent.state.filled_quantity.units == 3
    assert recovered.intent.cash_admission == saved.cash_admission
    assert not recovered.account_reconciled


@pytest.mark.parametrize("fault", ["timeout", "http", "schema", "type", "large"])
def test_uncertain_responses_never_retry_or_release_money(
    tmp_path: Path,
    fault: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    calls = 0

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        nonlocal calls
        calls += 1
        if fault == "timeout":
            raise OSError("private credential must not escape")
        return SubmissionResponse(
            503 if fault == "http" else (True if fault == "type" else 200),
            b"x" * 5_000_001 if fault == "large" else b"{}",
        )

    with pytest.raises(SubmissionError, match="outcome_requires_reconciliation") as caught:
        dispatch_reserved_submission(
            store, saved.state.order_id, gate=allow, send=send, clock=lambda: AT
        )
    assert "private" not in str(caught.value)
    current = store.latest(saved.state.order_id)
    assert current is not None and current.state.status is OrderStatus.UNKNOWN
    assert current.cash_admission == saved.cash_admission and calls == 1
    phase = (
        "transport"
        if fault == "timeout"
        else ("receipt_ingestion" if fault == "schema" else "response_validation")
    )
    assert f"submission_requires_reconciliation phase={phase}" in caplog.text
    assert "private credential" not in caplog.text


@pytest.mark.parametrize("fault", ["stale", "future", "account_revision", "legacy", "gate"])
def test_preclaim_failures_cannot_send(tmp_path: Path, fault: str) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    now = AT
    if fault == "stale":
        now = OBSERVED + timedelta(seconds=6)
    elif fault == "future":
        now = OBSERVED - timedelta(seconds=1)
    elif fault == "account_revision":
        assert saved.command.tournament_id is not None
        SQLiteStateStore(store.path).append_with_economic_history(
            "new",
            AccountSnapshot(AT, account.snapshot.balance, (), (saved.state,)),
            (seed(),),
            tournament_id=saved.command.tournament_id.value,
            proof_scope="linked_one_side_purchase_budget",
        )
    elif fault == "legacy":
        from tests.integration.test_durable_order_recovery import PROVENANCE, command

        store = SQLiteIntentStore(tmp_path / "legacy.sqlite3")
        saved = store.register(Identifier("legacy"), command(), PROVENANCE, at=AT)

    def gate(intent: DurableIntent, at: object) -> None:
        if fault == "gate":
            raise SubmissionError("simulation_gate_denied")

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        pytest.fail("a blocked intent reached transport")

    with pytest.raises((SubmissionError, IntentStoreError)):
        dispatch_reserved_submission(
            store, saved.state.order_id, gate=gate, send=send, clock=lambda: now
        )
    assert store.latest(saved.state.order_id) == saved


def test_competing_dispatchers_send_only_once(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    barrier = Barrier(2)
    calls: list[PreparedHttpRequest] = []

    def attempt(_: int) -> bool:
        def gate(intent: DurableIntent, at: object) -> None:
            if intent.state.status is OrderStatus.RISK_APPROVED:
                barrier.wait(timeout=10)

        def send(request: PreparedHttpRequest) -> SubmissionResponse:
            calls.append(request)
            return SubmissionResponse(200, exact_json(response()).encode())

        try:
            dispatch_reserved_submission(
                SQLiteIntentStore(store.path),
                saved.state.order_id,
                gate=gate,
                send=send,
                clock=lambda: AT,
            )
            return True
        except IntentStoreError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, (1, 2))) == [False, True]
    assert len(calls) == 1


def test_process_death_after_claim_recovers_without_resending(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        dispatch_reserved_submission(
            store, saved.state.order_id, gate=allow, send=send, clock=lambda: AT
        )
    restored = SQLiteIntentStore(store.path)
    pending = restored.latest(saved.state.order_id)
    assert pending is not None and pending.state.status is OrderStatus.SUBMITTED
    unknown = restored.recover_inflight(saved.state.order_id, Identifier("restart"), at=AT)
    assert unknown.state.status is OrderStatus.UNKNOWN
    with pytest.raises(SubmissionError):
        dispatch_reserved_submission(
            restored, saved.state.order_id, gate=allow, send=send, clock=lambda: AT
        )


@pytest.mark.parametrize("fault", ["halt", "delay"])
def test_gate_change_after_claim_withdraws_exact_unsent_claim(tmp_path: Path, fault: str) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    now = AT

    def gate(intent: DurableIntent, at: object) -> None:
        nonlocal now
        if intent.state.status is OrderStatus.SUBMITTED:
            if fault == "halt":
                raise SubmissionError("simulation_halted")
            now = OBSERVED + timedelta(seconds=6)

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        pytest.fail("halted or stale submission reached transport")

    with pytest.raises(SubmissionError, match="not_sent_account_refresh_required"):
        dispatch_reserved_submission(
            store, saved.state.order_id, gate=gate, send=send, clock=lambda: now
        )
    current = store.latest(saved.state.order_id)
    assert current is not None and current.unsent_abandonment_verified
    assert current.cash_admission == saved.cash_admission
    assert SQLiteIntentStore(store.path).all() == (current,)


def test_fixed_transport_preflight_refusal_is_proven_unsent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    budget = ReadBudget(clock=lambda: 1)
    budget.blocked_until = 61
    monkeypatch.setattr("susqali.adapters.susq.order_transport.read_budget", lambda _: budget)
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: pytest.fail("network opened"))
    transport = TournamentOrderTransport(
        ApiCredential("synthetic-http"), saved.command, lambda: True, clock=lambda: AT
    )
    with pytest.raises(SubmissionError, match="not_sent_account_refresh_required"):
        dispatch_reserved_submission(
            store, saved.state.order_id, gate=allow, send=transport, clock=lambda: AT
        )
    current = store.latest(saved.state.order_id)
    assert current is not None and current.unsent_abandonment_verified
    assert SQLiteIntentStore(store.path).all() == (current,)


def test_unsent_claim_withdrawal_cannot_release_unknown_or_changed_claim(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    claimed = store.claim_submission(saved.state.order_id, at=AT, expected_revision=saved.revision)
    unknown = store.recover_inflight(saved.state.order_id, Identifier("lost-process"), at=AT)
    for revision in (claimed.revision, unknown.revision):
        with pytest.raises(IntentStoreError):
            store.abandon_claimed_unsent(saved.state.order_id, at=AT, expected_revision=revision)
    assert store.latest(saved.state.order_id) == unknown


def test_failed_unsent_withdrawal_retains_claim_and_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)

    def gate(intent: DurableIntent, at: object) -> None:
        if intent.state.status is OrderStatus.SUBMITTED:
            raise SubmissionError("simulation_halted")

    def fail(*_: Any, **__: Any) -> None:
        raise OSError("simulated durable write failure")

    monkeypatch.setattr(store, "abandon_claimed_unsent", fail)
    with pytest.raises(SubmissionError, match="outcome_requires_reconciliation"):
        dispatch_reserved_submission(
            store,
            saved.state.order_id,
            gate=gate,
            send=lambda _: pytest.fail("network reached"),
            clock=lambda: AT,
        )
    current = store.latest(saved.state.order_id)
    assert current is not None and current.state.status is OrderStatus.UNKNOWN
    assert not current.unsent_abandonment_verified
