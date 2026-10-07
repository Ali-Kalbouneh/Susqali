import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.order_reads import read_order_witness
from susqali.domain.values import Identifier, Price, Quantity
from susqali.execution.intent_store import IntentProvenance, IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.recovery import recover_known_order
from susqali.execution.susq_orders import IdempotencyKey, OrderAction, PlaceOrderCommand
from susqali.risk.portfolio import ContractSide
from susqali.storage.source import exact_json
from tests.contract.test_susq_account import UUID
from tests.contract.test_susq_order_reads import Reader, detail, page, wire

T0 = datetime(2026, 10, 1, 11, 59, 59, tzinfo=UTC)
CHECKED = T0 + timedelta(seconds=21)
LOCAL = Identifier("local-one")
PROVENANCE = IntentProvenance(Identifier("decision-one"), "a" * 64, "b" * 64, "c" * 64, 1)


def command(*, side: ContractSide = ContractSide.YES, quantity: int = 4) -> PlaceOrderCommand:
    return PlaceOrderCommand(
        IdempotencyKey("synthetic-placement-one"),
        Identifier("36"),
        side,
        OrderAction.BUY,
        Quantity(quantity),
        Price.from_string("0.42"),
        tournament_id=Identifier(UUID),
    )


def setup(
    path: Path, *, acknowledged: bool = True, side: ContractSide = ContractSide.YES
) -> SQLiteIntentStore:
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, command(side=side), PROVENANCE, at=T0)
    saved = store.event(
        LOCAL,
        Identifier("submit"),
        OrderEvent(OrderEventKind.SUBMIT),
        at=T0 + timedelta(seconds=1),
        expected_revision=saved.revision,
    )
    if acknowledged:
        saved = store.event(
            LOCAL,
            Identifier("ack"),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            at=T0 + timedelta(seconds=2),
            expected_revision=saved.revision,
        )
        store.event(
            LOCAL,
            Identifier("cancel"),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
            at=T0 + timedelta(seconds=3),
            expected_revision=saved.revision,
        )
    return store


class WitnessReader(Reader):
    def __init__(self, *, side: str = "yes", full: bool = False, fault: str = "") -> None:
        row = page(side=side)
        self.full, self.fault = full, fault
        if full:
            row["data"][0]["quantity"] = row["totalQuantityFilled"] = 4 if side == "yes" else -4
        # Order-specific REST fills are side-relative for both YES and NO.
        if fault == "fractional":
            row["data"][0]["quantity"] = row["totalQuantityFilled"] = Decimal("2.5")
        if fault == "limit":
            row["data"][0]["price"] = row["avgFillPrice"] = Decimal(".43")
        super().__init__([row], status=404 if fault == "missing" else 200)

    def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
        if kwargs.get("fills"):
            return super().get_order(*args, **kwargs)
        self.details += 1
        row = detail()
        row["side"] = self.pages[0]["data"][0]["side"]
        if self.full:
            row.update(open=False, quantity=4)
        if self.fault == "closedpartial":
            row.update(open=False, quantity=4)
        if self.fault == "quantity":
            row["quantity"] = 4
        if self.fault == "price":
            row["priceLimit"] = Decimal(".425")
        if self.fault == "exchange":
            row["exchangeId"] = "37"
        if self.fault == "expiration":
            row["expirationDate"] = "2026-10-01T13:00:00Z"
        return PublicResponse(self.status, wire(row))


@pytest.mark.parametrize("side", [ContractSide.YES, ContractSide.NO])
@pytest.mark.parametrize("full", [False, True])
def test_known_identity_recovers_exact_lifecycle_and_original_command_without_authority(
    tmp_path: Path, side: ContractSide, full: bool
) -> None:
    path = tmp_path / "private" / "intents.sqlite3"
    setup(path, side=side)
    result = recover_known_order(
        SQLiteIntentStore(path),
        WitnessReader(side=side.value, full=full),
        LOCAL,
        Identifier("recovery"),
        clock=lambda: CHECKED,
    )
    assert result.intent.state.status is (
        OrderStatus.FILLED if full else OrderStatus.PARTIALLY_FILLED
    )
    assert result.intent.state.requested_quantity == Quantity(4)
    assert result.intent.state.filled_quantity == Quantity(4 if full else 3)
    assert result.intent.command == command(side=side) and result.intent.provenance == PROVENANCE
    assert not result.order_submission_available and not result.account_reconciled
    assert SQLiteIntentStore(path).latest(LOCAL) == result.intent
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert "synthetic-placement" not in repr(result)


def test_lost_acknowledgement_stays_unknown_without_reading_or_replacing(tmp_path: Path) -> None:
    store = setup(tmp_path / "lost.sqlite3", acknowledged=False)

    class Forbidden(WitnessReader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            raise AssertionError("cannot guess venue identity")

    result = recover_known_order(
        store, Forbidden(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert result.intent.state.status is OrderStatus.UNKNOWN
    assert result.intent.state.uncertain_from is OrderStatus.SUBMITTED
    assert result.reason == "original_acknowledgement_identity_required"
    assert store.register(LOCAL, command(), PROVENANCE, at=CHECKED) == result.intent
    with pytest.raises(IntentStoreError, match="command_conflict"):
        store.register(LOCAL, command(quantity=5), PROVENANCE, at=CHECKED)
    with pytest.raises(IntentStoreError):
        store.register(Identifier("replacement"), command(), PROVENANCE, at=CHECKED)
    with pytest.raises(IntentStoreError):
        store.event(
            LOCAL,
            Identifier("resubmit"),
            OrderEvent(OrderEventKind.SUBMIT),
            at=CHECKED,
            expected_revision=result.intent.revision,
        )
    assert store.latest(LOCAL) == result.intent


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "closedpartial",
        "quantity",
        "price",
        "exchange",
        "expiration",
        "limit",
    ],
)
def test_conflicting_or_incomplete_evidence_preserves_unknown(tmp_path: Path, fault: str) -> None:
    store = setup(tmp_path / "blocked.sqlite3")
    pending = store.recover_inflight(LOCAL, Identifier("restart"), at=CHECKED)
    result = recover_known_order(
        store, WitnessReader(fault=fault), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert result.intent == pending and result.intent.state.status is OrderStatus.UNKNOWN
    assert store.latest(LOCAL) == pending and not result.order_submission_available


def test_fractional_execution_recovers_exactly_and_survives_journal_replay(tmp_path: Path) -> None:
    path = tmp_path / "fractional.sqlite3"
    store = setup(path)
    result = recover_known_order(
        store,
        WitnessReader(fault="fractional"),
        LOCAL,
        Identifier("recover"),
        clock=lambda: CHECKED,
    )
    assert result.intent.state.status is OrderStatus.PARTIALLY_FILLED
    assert result.intent.state.filled_quantity.units == Decimal("2.5")
    assert result.intent.state.fills[0].quantity.units == Decimal("2.5")
    assert result.intent.command.quantity == Quantity(4)
    assert SQLiteIntentStore(path).latest(LOCAL) == result.intent


def test_observed_fill_identity_cannot_be_rewritten(tmp_path: Path) -> None:
    path = tmp_path / "observed.sqlite3"
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, command(), PROVENANCE, at=T0)
    for index, event in enumerate(
        [
            OrderEvent(OrderEventKind.SUBMIT),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            OrderEvent(OrderEventKind.PARTIAL_FILL, Quantity(2), fill_id=Identifier("1")),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
        ],
        1,
    ):
        saved = store.event(
            LOCAL,
            Identifier(f"event-{index}"),
            event,
            at=T0 + timedelta(seconds=index),
            expected_revision=saved.revision,
        )
    pending = store.recover_inflight(LOCAL, Identifier("restart"), at=CHECKED)
    with pytest.raises(IntentStoreError):
        recover_known_order(
            store, WitnessReader(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
        )
    assert store.latest(LOCAL) == pending


def test_failed_submit_commit_never_advances_to_submitted(tmp_path: Path) -> None:
    path = tmp_path / "fault.sqlite3"
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, command(), PROVENANCE, at=T0)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TRIGGER fail_insert BEFORE INSERT ON order_intent_events "
            "BEGIN SELECT RAISE(ABORT, 'private injected error'); END"
        )
        connection.commit()
    with pytest.raises(IntentStoreError, match="write_failed") as error:
        store.event(
            LOCAL,
            Identifier("submit"),
            OrderEvent(OrderEventKind.SUBMIT),
            at=CHECKED,
            expected_revision=saved.revision,
        )
    assert "private injected" not in str(error.value)
    assert SQLiteIntentStore(path).latest(LOCAL) == saved


def test_actual_process_exit_after_submission_recovers_as_unknown(tmp_path: Path) -> None:
    path = tmp_path / "crash.sqlite3"
    script = """import os,sys
from pathlib import Path
from tests.integration.test_durable_order_recovery import setup
setup(Path(sys.argv[1]),acknowledged=False)
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", script, str(path)], check=True)
    result = recover_known_order(
        SQLiteIntentStore(path),
        WitnessReader(),
        LOCAL,
        Identifier("restart"),
        clock=lambda: CHECKED,
    )
    assert result.intent.state.status is OrderStatus.UNKNOWN and result.intent.command == command()
    assert result.intent.state.venue_order_id is None


@pytest.mark.parametrize("mutation", ["payload", "link", "delete", "logical"])
def test_corrupt_journal_cannot_recover_or_append(tmp_path: Path, mutation: str) -> None:
    from susqali.execution.intent_store import _digest

    path = tmp_path / "corrupt.sqlite3"
    store = setup(path, acknowledged=False)
    with closing(sqlite3.connect(path)) as connection:
        if mutation == "payload":
            connection.execute(
                "UPDATE order_intent_events SET payload=? WHERE revision=1", (b"{}",)
            )
        elif mutation == "link":
            connection.execute("UPDATE order_intent_events SET previous_sha='bad' WHERE revision=2")
        elif mutation == "delete":
            connection.execute("DELETE FROM order_intent_events WHERE revision=1")
        else:
            revision, link, payload = connection.execute(
                "SELECT revision,previous_sha,payload FROM order_intent_events WHERE revision=2"
            ).fetchone()
            import json

            value = json.loads(payload)
            value["data"]["kind"] = "acknowledge"
            value["data"]["venue_id"] = "1"
            raw = exact_json(value).encode()
            connection.execute(
                "UPDATE order_intent_events SET payload=?,sha=? WHERE revision=?",
                (raw, _digest(revision, link, raw), revision),
            )
        connection.commit()
    with pytest.raises(IntentStoreError):
        store.latest(LOCAL)
    with pytest.raises(IntentStoreError):
        store.register(
            Identifier("new"),
            replace(command(), idempotency_key=IdempotencyKey("other")),
            PROVENANCE,
            at=CHECKED,
        )


def test_stale_revision_and_duplicate_source_conflicts_are_atomic(tmp_path: Path) -> None:
    path = tmp_path / "revision.sqlite3"
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, command(), PROVENANCE, at=T0)
    event = OrderEvent(OrderEventKind.SUBMIT)
    submitted = store.event(
        LOCAL, Identifier("submit"), event, at=CHECKED, expected_revision=saved.revision
    )
    assert (
        store.event(
            LOCAL, Identifier("submit"), event, at=CHECKED, expected_revision=saved.revision
        )
        == submitted
    )
    with pytest.raises(IntentStoreError):
        store.event(LOCAL, Identifier("new"), event, at=CHECKED, expected_revision=saved.revision)
    with pytest.raises(IntentStoreError):
        store.event(
            LOCAL,
            Identifier("submit"),
            event,
            at=CHECKED + timedelta(seconds=1),
            expected_revision=saved.revision,
        )
    assert store.latest(LOCAL) == submitted


def test_recovery_is_independent_of_ambient_decimal_context(tmp_path: Path) -> None:
    store = setup(tmp_path / "precision.sqlite3")
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        result = recover_known_order(
            store, WitnessReader(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
        )
    assert result.intent.state.filled_quantity == Quantity(3)


def test_stale_witness_cannot_reconcile(tmp_path: Path) -> None:
    store = setup(tmp_path / "stale.sqlite3")
    pending = store.recover_inflight(LOCAL, Identifier("restart"), at=CHECKED)
    witness = read_order_witness(
        WitnessReader(), order_id=1, tournament_id=UUID, clock=lambda: CHECKED
    )
    with pytest.raises(IntentStoreError, match="stale"):
        store.reconcile(
            LOCAL,
            Identifier("recover"),
            witness,
            at=CHECKED + timedelta(seconds=6),
            expected_revision=pending.revision,
        )
    assert store.latest(LOCAL) == pending


def test_different_idempotency_key_cannot_replace_unknown_order(tmp_path: Path) -> None:
    store = setup(tmp_path / "unknown.sqlite3", acknowledged=False)
    pending = store.recover_inflight(LOCAL, Identifier("restart"), at=CHECKED)
    with pytest.raises(IntentStoreError, match="unresolved_order_blocks_registration"):
        store.register(
            Identifier("replacement"),
            replace(command(), idempotency_key=IdempotencyKey("different-key")),
            PROVENANCE,
            at=CHECKED,
        )
    assert store.latest(LOCAL) == pending


def test_multiple_fill_pages_survive_durable_recovery(tmp_path: Path) -> None:
    path = tmp_path / "many.sqlite3"
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, command(quantity=201), PROVENANCE, at=T0)
    for index, event in enumerate(
        [
            OrderEvent(OrderEventKind.SUBMIT),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
        ],
        1,
    ):
        saved = store.event(
            LOCAL,
            Identifier(f"event-{index}"),
            event,
            at=T0 + timedelta(seconds=index),
            expected_revision=saved.revision,
        )
    first, second = page(cursor="1"), page()
    fills = [dict(first["data"][0], id=i, quantity=1) for i in range(1, 202)]
    first.update(data=fills[:200], totalQuantityFilled=201)
    second.update(data=fills[200:], totalQuantityFilled=201)

    class Many(Reader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            if kwargs.get("fills"):
                return super().get_order(*args, **kwargs)
            return PublicResponse(200, wire(dict(detail(), open=False, quantity=201)))

    result = recover_known_order(
        store, Many([first, second]), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert result.intent.state.status is OrderStatus.FILLED
    assert (
        len(result.intent.state.fills) == 201
        and SQLiteIntentStore(path).latest(LOCAL) == result.intent
    )


def test_unfilled_known_order_recovers_acknowledged(tmp_path: Path) -> None:
    store = setup(tmp_path / "unfilled.sqlite3")
    row = page()
    row.update(data=[], totalQuantityFilled=0, avgFillPrice=None)
    result = recover_known_order(
        store, Reader([row]), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert result.intent.state.status is OrderStatus.ACKNOWLEDGED
    assert not result.intent.state.fills
    again = recover_known_order(
        store, Reader([row]), LOCAL, Identifier("again"), clock=lambda: CHECKED
    )
    assert again.intent == result.intent and again.reason == "order_already_resolved"


def test_expired_open_flag_cannot_infer_terminal_reason(tmp_path: Path) -> None:
    path = tmp_path / "expired.sqlite3"
    expiration = T0 + timedelta(seconds=6)
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, replace(command(), expiration_at=expiration), PROVENANCE, at=T0)
    for index, event in enumerate(
        [
            OrderEvent(OrderEventKind.SUBMIT),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
        ],
        1,
    ):
        saved = store.event(
            LOCAL,
            Identifier(f"event-{index}"),
            event,
            at=T0 + timedelta(seconds=index),
            expected_revision=saved.revision,
        )

    class Expired(WitnessReader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            if kwargs.get("fills"):
                return super().get_order(*args, **kwargs)
            return PublicResponse(200, wire(dict(detail(), expirationDate=expiration.isoformat())))

    result = recover_known_order(
        store, Expired(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert (
        result.intent.state.status is OrderStatus.UNKNOWN
        and result.reason == "terminal_order_witness_incomplete"
    )


@pytest.mark.parametrize("kind", ["sell", "market"])
def test_unsupported_command_recovery_does_not_grant_authority(tmp_path: Path, kind: str) -> None:
    store = SQLiteIntentStore(tmp_path / "unsupported.sqlite3")
    cmd = (
        replace(command(), action=OrderAction.SELL)
        if kind == "sell"
        else replace(command(), limit_price=None)
    )
    saved = store.register(LOCAL, cmd, PROVENANCE, at=T0)
    for index, event in enumerate(
        [
            OrderEvent(OrderEventKind.SUBMIT),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
        ],
        1,
    ):
        saved = store.event(
            LOCAL,
            Identifier(f"event-{index}"),
            event,
            at=T0 + timedelta(seconds=index),
            expected_revision=saved.revision,
        )
    result = recover_known_order(
        store, WitnessReader(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert result.intent.state.status is OrderStatus.UNKNOWN
    assert result.reason == "order_witness_conflicts_or_unsupported"


@pytest.mark.parametrize("path", ["", ":memory:"])
def test_intent_store_requires_durable_path(path: str) -> None:
    with pytest.raises(IntentStoreError):
        SQLiteIntentStore(path)


def test_corrupt_database_and_symlink_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.sqlite3"
    path.write_bytes(b"corrupt private original")
    with pytest.raises(IntentStoreError):
        SQLiteIntentStore(path)
    assert path.read_bytes() == b"corrupt private original"
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(IntentStoreError):
        SQLiteIntentStore(link)


@pytest.mark.parametrize(
    "change", [{"configuration_hash": "x"}, {"account_revision": True}, {"account_revision": 0}]
)
def test_invalid_provenance_cannot_register(change: dict[str, Any]) -> None:
    with pytest.raises(IntentStoreError):
        replace(PROVENANCE, **change)


def test_timestamp_regression_and_invalid_venue_identity_cannot_commit(tmp_path: Path) -> None:
    store = setup(tmp_path / "times.sqlite3", acknowledged=False)
    prior = store.latest(LOCAL)
    assert prior is not None
    with pytest.raises(IntentStoreError):
        store.event(
            LOCAL,
            Identifier("old"),
            OrderEvent(OrderEventKind.SUBMIT_TIMEOUT),
            at=T0,
            expected_revision=prior.revision,
        )
    with pytest.raises(IntentStoreError):
        store.event(
            LOCAL,
            Identifier("bad-ack"),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("01")),
            at=CHECKED,
            expected_revision=prior.revision,
        )
    assert store.latest(LOCAL) == prior


def test_missing_intent_cannot_start_recovery(tmp_path: Path) -> None:
    store = SQLiteIntentStore(tmp_path / "empty.sqlite3")
    with pytest.raises(IntentStoreError, match="not_found"):
        recover_known_order(
            store, WitnessReader(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
        )
    with pytest.raises(IntentStoreError, match="not_found"):
        store.recover_inflight(LOCAL, Identifier("recover"), at=CHECKED)


def test_prepared_second_order_cannot_submit_while_first_is_unknown(tmp_path: Path) -> None:
    store = SQLiteIntentStore(tmp_path / "two.sqlite3")
    first = store.register(LOCAL, command(), PROVENANCE, at=T0)
    second_id = Identifier("second")
    second = store.register(
        second_id,
        replace(command(), idempotency_key=IdempotencyKey("second-key")),
        PROVENANCE,
        at=T0,
    )
    first = store.event(
        LOCAL,
        Identifier("submit"),
        OrderEvent(OrderEventKind.SUBMIT),
        at=T0 + timedelta(seconds=1),
        expected_revision=first.revision,
    )
    first = store.recover_inflight(LOCAL, Identifier("restart"), at=CHECKED)
    with pytest.raises(IntentStoreError, match="unresolved_order_blocks_submission"):
        store.event(
            second_id,
            Identifier("second-submit"),
            OrderEvent(OrderEventKind.SUBMIT),
            at=CHECKED,
            expected_revision=second.revision,
        )
    assert store.latest(second_id) == second and store.latest(LOCAL) == first


def test_expired_original_command_cannot_submit(tmp_path: Path) -> None:
    store = SQLiteIntentStore(tmp_path / "expiration.sqlite3")
    saved = store.register(
        LOCAL, replace(command(), expiration_at=T0 + timedelta(seconds=5)), PROVENANCE, at=T0
    )
    with pytest.raises(IntentStoreError):
        store.event(
            LOCAL,
            Identifier("late"),
            OrderEvent(OrderEventKind.SUBMIT),
            at=CHECKED,
            expected_revision=saved.revision,
        )
    assert store.latest(LOCAL) == saved


@pytest.mark.parametrize(
    "mutation",
    [
        "root_extra",
        "command_extra",
        "event_extra",
        "witness_extra",
        "witness_exchange",
        "witness_cursor",
    ],
)
def test_valid_checksums_do_not_bypass_journal_schema_validation(
    tmp_path: Path, mutation: str
) -> None:
    import json

    from susqali.execution.intent_store import _digest

    path = tmp_path / "schema.sqlite3"
    store = setup(path)
    recover_known_order(store, WitnessReader(), LOCAL, Identifier("recover"), clock=lambda: CHECKED)
    revision = (
        1 if mutation in ("root_extra", "command_extra") else 2 if mutation == "event_extra" else 6
    )
    with closing(sqlite3.connect(path)) as connection:
        link, raw = connection.execute(
            "SELECT previous_sha,payload FROM order_intent_events WHERE revision=?", (revision,)
        ).fetchone()
        value = json.loads(raw, parse_float=Decimal)
        if mutation == "root_extra":
            value["private_extra"] = "invalid"
        elif mutation == "command_extra":
            value["data"]["command"]["extra"] = "invalid"
        elif mutation == "event_extra" or mutation == "witness_extra":
            value["data"]["extra"] = "invalid"
        elif mutation == "witness_exchange":
            value["data"]["fills"]["exchangeId"] = "37"
        else:
            value["data"]["fills"]["pagination"].update(hasMore=True, nextCursor="missing")
        payload = exact_json(value).encode()
        connection.execute(
            "UPDATE order_intent_events SET payload=?,sha=? WHERE revision=?",
            (payload, _digest(revision, link, payload), revision),
        )
        connection.commit()
    with pytest.raises(IntentStoreError):
        store.latest(LOCAL)


@pytest.mark.parametrize("fault", ["total", "average", "future", "overfill"])
def test_constructed_witness_cannot_bypass_financial_cross_checks(
    tmp_path: Path, fault: str
) -> None:
    from susqali.execution.intent_store import recovery_snapshot

    store = setup(tmp_path / "checks.sqlite3")
    pending = store.recover_inflight(LOCAL, Identifier("restart"), at=CHECKED)
    witness = read_order_witness(
        WitnessReader(), order_id=1, tournament_id=UUID, clock=lambda: CHECKED
    )
    if fault == "total":
        witness = replace(witness, signed_total=Decimal(4))
    elif fault == "average":
        witness = replace(witness, average_price=Decimal(".41"))
    elif fault == "future":
        witness = replace(witness, checked_at=CHECKED + timedelta(seconds=1))
    else:
        witness = replace(
            witness,
            fills=(replace(witness.fills[0], signed_quantity=Decimal(5)),),
            signed_total=Decimal(5),
        )
    with pytest.raises(IntentStoreError):
        recovery_snapshot(pending, witness, at=CHECKED)
    assert store.latest(LOCAL) == pending


@pytest.mark.parametrize("offset_ms", [0, -1, 1])
def test_recovery_accepts_only_exact_engine_millisecond_expiry_truncation(
    tmp_path: Path,
    offset_ms: int,
) -> None:
    store = SQLiteIntentStore(tmp_path / "precision.sqlite3")
    expiration = T0 + timedelta(seconds=60, microseconds=123456)
    cmd = replace(command(), expiration_at=expiration)
    saved = store.register(LOCAL, cmd, PROVENANCE, at=T0)
    for index, event in enumerate(
        [
            OrderEvent(OrderEventKind.SUBMIT),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
        ],
        1,
    ):
        saved = store.event(
            LOCAL,
            Identifier(f"precision-{index}"),
            event,
            at=T0 + timedelta(seconds=index),
            expected_revision=saved.revision,
        )
    engine_expiry = expiration.replace(microsecond=123000) + timedelta(milliseconds=offset_ms)

    class EngineMilliseconds(WitnessReader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            response = super().get_order(*args, **kwargs)
            if kwargs.get("fills"):
                return response
            from susqali.adapters.susq.readonly import _load

            row = _load(response.body)
            assert isinstance(row, dict)
            row["expirationDate"] = engine_expiry.isoformat()
            return PublicResponse(response.status, exact_json(row).encode())

    result = recover_known_order(
        store,
        EngineMilliseconds(full=True),
        LOCAL,
        Identifier("precision-recovery"),
        clock=lambda: CHECKED,
    )
    assert result.intent.state.status is (
        OrderStatus.FILLED if offset_ms == 0 else OrderStatus.UNKNOWN
    )
    assert result.intent.command == cmd
    assert SQLiteIntentStore(store.path).all() == (result.intent,)
