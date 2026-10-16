from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.receipts import placement_request_digest
from susqali.domain.values import Identifier
from susqali.execution.intent_store import IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.recovery import recover_known_order
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore
from susqali.storage.source import exact_json
from tests.contract.test_susq_account import UUID
from tests.contract.test_susq_order_reads import detail, wire
from tests.contract.test_susq_receipts import response
from tests.integration.test_durable_order_recovery import (
    CHECKED,
    LOCAL,
    T0,
    WitnessReader,
    command,
    setup,
)


@pytest.mark.parametrize("full", [False, True])
def test_lost_ack_identity_binds_exact_original_response_then_requires_scoped_rest(
    tmp_path: Path, full: bool
) -> None:
    path = tmp_path / "lost.sqlite3"
    store = setup(path, acknowledged=False)
    pending = store.recover_inflight(LOCAL, Identifier("restart"), at=CHECKED)
    receipt = store.placement_response(
        LOCAL,
        Identifier("response"),
        exact_json(response()).encode(),
        request_sha256=placement_request_digest(command(), prepared_at=T0),
        at=CHECKED,
        expected_revision=pending.revision,
    )
    assert (
        receipt.state.status is OrderStatus.UNKNOWN
        and receipt.state.venue_order_id == Identifier("1")
    )
    assert (
        receipt.state.accepted_quantity is not None and receipt.state.accepted_quantity.units == 4
    )
    result = recover_known_order(
        SQLiteIntentStore(path),
        WitnessReader(full=full),
        LOCAL,
        Identifier("recover"),
        clock=lambda: CHECKED + timedelta(seconds=1),
    )
    assert result.intent.state.status is (
        OrderStatus.FILLED if full else OrderStatus.PARTIALLY_FILLED
    )
    assert not result.account_reconciled and not result.order_submission_available
    assert SQLiteIntentStore(path).latest(LOCAL) == result.intent


def test_resized_admission_fills_without_rewriting_original_requested_quantity(
    tmp_path: Path,
) -> None:
    path = tmp_path / "resize.sqlite3"
    store = setup(path, acknowledged=False)
    pending = store.latest(LOCAL)
    assert pending is not None
    bound = store.placement_response(
        LOCAL,
        Identifier("response"),
        exact_json(response(open=False, quantity=3, remainingQuantity=0)).encode(),
        request_sha256=placement_request_digest(command(), prepared_at=T0),
        at=CHECKED,
        expected_revision=pending.revision,
    )

    class Resized(WitnessReader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            if kwargs.get("fills"):
                return super().get_order(*args, **kwargs)
            return PublicResponse(200, wire(dict(detail(), open=False, quantity=3)))

    result = recover_known_order(
        store, Resized(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert result.intent.state.status is OrderStatus.FILLED
    assert (
        result.intent.state.filled_quantity.units
        == result.intent.state.executable_quantity.units
        == 3
    )
    assert result.intent.state.requested_quantity.units == result.intent.command.quantity.units == 4
    accounts = SQLiteStateStore(tmp_path / "account.sqlite3")
    saved = accounts.append(
        "normalized", AccountSnapshot(CHECKED, Decimal(100), (), (result.intent.state,))
    )
    assert SQLiteStateStore(tmp_path / "account.sqlite3").latest() == saved
    assert bound.command == result.intent.command


@pytest.mark.parametrize("fault", ["digest", "response_change", "identity_change"])
def test_unbound_or_conflicting_replay_never_changes_identity(tmp_path: Path, fault: str) -> None:
    store = setup(tmp_path / "conflict.sqlite3", acknowledged=False)
    pending = store.latest(LOCAL)
    assert pending is not None
    digest = placement_request_digest(command(), prepared_at=T0)
    if fault != "digest":
        pending = store.placement_response(
            LOCAL,
            Identifier("response"),
            exact_json(response()).encode(),
            request_sha256=digest,
            at=CHECKED,
            expected_revision=pending.revision,
        )
    row = (
        response(totalCost=Decimal("1.27"))
        if fault == "response_change"
        else response(orderId=2)
        if fault == "identity_change"
        else response()
    )
    with pytest.raises((IntentStoreError, ValueError)):
        store.placement_response(
            LOCAL,
            Identifier("conflict"),
            exact_json(row).encode(),
            request_sha256="0" * 64 if fault == "digest" else digest,
            at=CHECKED,
            expected_revision=pending.revision,
        )
    assert store.latest(LOCAL) == pending


@pytest.mark.parametrize("closed", [False, True])
def test_cancel_confirmation_waits_for_complete_closed_fill_history(
    tmp_path: Path, closed: bool
) -> None:
    path = tmp_path / "cancel.sqlite3"
    store = setup(path)
    pending = store.latest(LOCAL)
    assert pending is not None
    receipt = store.cancellation_response(
        LOCAL,
        Identifier("cancel-response"),
        exact_json(
            {"orderId": 1, "tournamentId": UUID, "message": "private venue message must disappear"}
        ).encode(),
        at=CHECKED,
        expected_revision=pending.revision,
    )
    assert receipt.state.status is OrderStatus.UNKNOWN and receipt.cancellation_receipt is not None
    result = recover_known_order(
        store,
        WitnessReader(fault="closedpartial" if closed else ""),
        LOCAL,
        Identifier("recover"),
        clock=lambda: CHECKED,
    )
    assert result.intent.state.status is (OrderStatus.CANCELLED if closed else OrderStatus.UNKNOWN)
    assert result.intent.state.filled_quantity.units == (3 if closed else 0)
    assert b"private venue message" not in path.read_bytes()
    assert SQLiteIntentStore(path).latest(LOCAL) == result.intent


def test_fill_race_can_resolve_full_order_after_cancel_confirmation(tmp_path: Path) -> None:
    store = setup(tmp_path / "race.sqlite3")
    pending = store.latest(LOCAL)
    assert pending is not None
    store.cancellation_response(
        LOCAL,
        Identifier("cancel-response"),
        exact_json({"orderId": 1, "tournamentId": UUID, "message": ""}).encode(),
        at=CHECKED,
        expected_revision=pending.revision,
    )
    result = recover_known_order(
        store, WitnessReader(full=True), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert (
        result.intent.state.status is OrderStatus.FILLED
        and result.intent.state.filled_quantity.units == 4
    )


def test_self_trade_prevention_has_explicit_terminal_evidence(tmp_path: Path) -> None:
    store = setup(tmp_path / "self.sqlite3", acknowledged=False)
    pending = store.latest(LOCAL)
    assert pending is not None
    store.placement_response(
        LOCAL,
        Identifier("response"),
        exact_json(response(open=False, terminalReasonCode="SelfTradePrevented")).encode(),
        request_sha256=placement_request_digest(command(), prepared_at=T0),
        at=CHECKED,
        expected_revision=pending.revision,
    )
    result = recover_known_order(
        store,
        WitnessReader(fault="closedpartial"),
        LOCAL,
        Identifier("recover"),
        clock=lambda: CHECKED,
    )
    assert (
        result.intent.state.status is OrderStatus.CANCELLED
        and result.intent.state.filled_quantity.units == 3
    )


def test_cancel_receipt_cannot_attach_before_cancel_request(tmp_path: Path) -> None:
    store = setup(tmp_path / "wrong.sqlite3", acknowledged=False)
    pending = store.latest(LOCAL)
    assert pending is not None
    with pytest.raises(IntentStoreError):
        store.cancellation_response(
            LOCAL,
            Identifier("receipt"),
            exact_json({"orderId": 1, "tournamentId": UUID, "message": ""}).encode(),
            at=CHECKED,
            expected_revision=pending.revision,
        )
    assert store.latest(LOCAL) == pending


@pytest.mark.parametrize(
    "reason,filled,expected",
    [
        ("UserRequested", 0, OrderStatus.CANCELLED),
        ("UserRequested", 3, OrderStatus.CANCELLED),
        ("SelfTradePrevented", 3, OrderStatus.CANCELLED),
        ("Other", 3, OrderStatus.UNKNOWN),
        ("UserRequested", None, OrderStatus.UNKNOWN),
        ("UserRequested", 2, OrderStatus.UNKNOWN),
    ],
)
def test_lost_cancel_response_recovers_only_explicit_matching_engine_terminal_evidence(
    tmp_path: Path, reason: str, filled: int | None, expected: OrderStatus
) -> None:
    path = tmp_path / "lost-cancel.sqlite3"
    store = setup(path)

    class TerminalReader(WitnessReader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            result = super().get_order(*args, **kwargs)
            import json

            row = json.loads(result.body, parse_float=Decimal)
            if not kwargs.get("fills"):
                row.update(terminalReasonCode=reason, quantityFilled=filled)
            elif filled == 0:
                row.update(data=[], totalQuantityFilled=0, avgFillPrice=None)
            return PublicResponse(200, wire(row))

    result = recover_known_order(
        store,
        TerminalReader(fault="closedpartial"),
        LOCAL,
        Identifier("recover"),
        clock=lambda: CHECKED,
    )
    assert result.intent.state.status is expected
    assert result.intent.cancellation_receipt is None
    assert not result.account_reconciled and not result.order_submission_available
    assert SQLiteIntentStore(path).latest(LOCAL) == result.intent
