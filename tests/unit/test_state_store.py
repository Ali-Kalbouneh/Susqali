import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.domain.values import Identifier, Quantity
from susqali.execution.orders import OrderFill, OrderState, OrderStatus
from susqali.execution.state_store import (
    AccountSnapshot,
    PositionRecord,
    ReconciliationResult,
    SQLiteStateStore,
    StateStoreError,
    reconcile_snapshots,
)
from susqali.risk.portfolio import ContractSide


def sample_snapshot(balance: str = "98765.4321") -> AccountSnapshot:
    return AccountSnapshot(
        datetime(2026, 10, 1, 12, tzinfo=UTC),
        Decimal(balance),
        (
            PositionRecord(
                Identifier("exchange-1"),
                Identifier("market-1"),
                ContractSide.YES,
                Decimal("3"),
                Decimal("1.2"),
            ),
        ),
        (
            OrderState(
                Identifier("client-order-1"),
                Quantity(5),
                OrderStatus.PARTIALLY_FILLED,
                Quantity(2),
                Identifier("venue-order-1"),
                (OrderFill(Identifier("fill-1"), Quantity(2)),),
            ),
        ),
    )


def test_snapshot_recovers_exactly_after_store_reopen(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    first = SQLiteStateStore(path).append("account-sync-1", sample_snapshot())

    recovered = SQLiteStateStore(path).latest()

    assert recovered == first
    assert recovered is not None
    assert recovered.snapshot.balance == Decimal("98765.4321")
    assert recovered.snapshot.positions[0].quantity == Decimal("3")
    assert recovered.snapshot.orders[0].fills == (OrderFill(Identifier("fill-1"), Quantity(2)),)


def test_repeated_source_id_is_idempotent_but_conflict_fails(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "state.sqlite3")
    first = store.append("sync-1", sample_snapshot())

    assert store.append("sync-1", sample_snapshot()) == first
    with pytest.raises(StateStoreError, match="conflicts"):
        store.append("sync-1", sample_snapshot("1"))
    assert store.latest() == first


def test_account_reconciliation_compares_cash_positions_orders_and_fills() -> None:
    expected = sample_snapshot()
    matching = AccountSnapshot(
        datetime(2026, 10, 1, 12, 1, tzinfo=UTC),
        expected.balance,
        expected.positions,
        expected.orders,
    )
    assert reconcile_snapshots(expected, matching) == ReconciliationResult(True, True, True, True)

    changed_fill = AccountSnapshot(
        matching.captured_at,
        matching.balance,
        matching.positions,
        (
            OrderState(
                Identifier("client-order-1"),
                Quantity(5),
                OrderStatus.PARTIALLY_FILLED,
                Quantity(2),
                Identifier("venue-order-1"),
                (OrderFill(Identifier("different-fill"), Quantity(2)),),
            ),
        ),
    )
    assert reconcile_snapshots(expected, changed_fill) == ReconciliationResult(
        False, True, True, False
    )


def test_stale_account_snapshot_cannot_be_appended(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "state.sqlite3")
    store.append("sync-new", sample_snapshot())
    old = AccountSnapshot(
        datetime(2026, 10, 1, 11, tzinfo=UTC),
        Decimal("1"),
        (),
        (),
    )
    with pytest.raises(StateStoreError, match="Stale"):
        store.append("sync-old", old)


def test_corrupt_snapshot_checksum_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    SQLiteStateStore(path).append("sync-1", sample_snapshot())
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE account_snapshots SET payload=?", (b"{}",))
        connection.commit()

    with pytest.raises(StateStoreError, match="checksum"):
        SQLiteStateStore(path).latest()


def test_account_snapshot_rejects_duplicate_positions() -> None:
    position = PositionRecord(
        Identifier("exchange-1"),
        Identifier("market-1"),
        ContractSide.YES,
        Decimal("1"),
        Decimal("0.5"),
    )
    with pytest.raises(StateStoreError, match="duplicate positions"):
        AccountSnapshot(
            datetime(2026, 10, 1, 12, tzinfo=UTC),
            Decimal("10"),
            (position, position),
            (),
        )


def test_opposite_sides_are_distinct_and_ordering_is_canonical(tmp_path: Path) -> None:
    from dataclasses import replace

    first = sample_snapshot()
    opposite = replace(first.positions[0], side=ContractSide.NO)
    snapshot = replace(first, positions=(*first.positions, opposite))
    reversed_snapshot = replace(snapshot, positions=tuple(reversed(snapshot.positions)))
    assert reconcile_snapshots(snapshot, reversed_snapshot).matches
    store = SQLiteStateStore(tmp_path / "positions.sqlite3")
    assert store.append("same", snapshot) == store.append("same", reversed_snapshot)


def test_stale_reconciliation_and_equal_time_conflict_fail_closed(tmp_path: Path) -> None:
    from dataclasses import replace
    from datetime import timedelta

    snapshot = sample_snapshot()
    with pytest.raises(StateStoreError, match="Stale"):
        reconcile_snapshots(
            snapshot, replace(snapshot, captured_at=snapshot.captured_at - timedelta(seconds=1))
        )
    store = SQLiteStateStore(tmp_path / "state.sqlite3")
    store.append("first", snapshot)
    with pytest.raises(StateStoreError, match="same timestamp"):
        store.append("second", replace(snapshot, balance=Decimal(1)))
    assert store.latest() is not None
    assert store.latest().snapshot == snapshot  # type: ignore[union-attr]


@pytest.mark.parametrize("path", ["", ":memory:"])
def test_ephemeral_databases_are_rejected(path: str) -> None:
    with pytest.raises(StateStoreError, match="filesystem"):
        SQLiteStateStore(path)


@pytest.mark.parametrize("amount", [1, 0.5, "1", Decimal("NaN"), Decimal("-1")])
def test_position_requires_exact_nonnegative_decimals(amount: object) -> None:
    from dataclasses import replace
    from typing import cast

    with pytest.raises(StateStoreError):
        replace(sample_snapshot().positions[0], quantity=cast(Decimal, amount))


def test_fill_reordering_survives_restart_and_reconciliation(tmp_path: Path) -> None:
    from dataclasses import replace

    original = sample_snapshot()
    fills = (OrderFill(Identifier("z"), Quantity(1)), OrderFill(Identifier("a"), Quantity(1)))
    snapshot = replace(original, orders=(replace(original.orders[0], fills=fills),))
    reversed_snapshot = replace(
        original, orders=(replace(original.orders[0], fills=tuple(reversed(fills))),)
    )
    assert reconcile_snapshots(snapshot, reversed_snapshot).matches
    store = SQLiteStateStore(tmp_path / "fills.sqlite3")
    saved = store.append("same", snapshot)
    assert store.append("same", reversed_snapshot) == saved
    assert SQLiteStateStore(tmp_path / "fills.sqlite3").latest() == saved


def test_checksum_valid_malformed_payload_still_fails_closed(tmp_path: Path) -> None:
    import hashlib
    import json

    path = tmp_path / "bad.sqlite3"
    store = SQLiteStateStore(path)
    store.append("initial", sample_snapshot())
    with closing(sqlite3.connect(path)) as connection:
        value = json.loads(
            connection.execute("SELECT payload FROM account_snapshots").fetchone()[0]
        )
        value["balance"] = 0.1
        payload = json.dumps(value).encode()
        connection.execute(
            "UPDATE account_snapshots SET payload=?, sha256=?",
            (payload, hashlib.sha256(payload).hexdigest()),
        )
        connection.commit()
    with pytest.raises(StateStoreError, match="decimal strings"):
        store.latest()
    with pytest.raises(StateStoreError):
        store.append("next", sample_snapshot())


def test_failed_write_preserves_previous_committed_snapshot(tmp_path: Path) -> None:
    from dataclasses import replace
    from datetime import timedelta

    path = tmp_path / "atomic.sqlite3"
    store = SQLiteStateStore(path)
    saved = store.append("initial", sample_snapshot())
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TRIGGER fail_insert BEFORE INSERT ON account_snapshots "
            "BEGIN SELECT RAISE(ABORT, 'injected write failure'); END"
        )
        connection.commit()
    with pytest.raises(StateStoreError, match="append"):
        store.append(
            "later",
            replace(saved.snapshot, captured_at=saved.snapshot.captured_at + timedelta(seconds=1)),
        )
    assert SQLiteStateStore(path).latest() == saved


def test_recovered_partial_fill_remains_idempotent(tmp_path: Path) -> None:
    from susqali.execution.orders import OrderEvent, OrderEventKind, transition_order

    path = tmp_path / "restart.sqlite3"
    SQLiteStateStore(path).append("initial", sample_snapshot())
    recovered = SQLiteStateStore(path).latest()
    assert recovered is not None
    order = recovered.snapshot.orders[0]
    duplicate = OrderEvent(OrderEventKind.PARTIAL_FILL, Quantity(2), fill_id=Identifier("fill-1"))
    assert transition_order(order, duplicate) is order
