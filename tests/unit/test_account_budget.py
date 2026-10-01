from dataclasses import replace
from datetime import timedelta
from decimal import Context, Decimal, Inexact, localcontext
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.values import Identifier, Price, Quantity
from susqali.execution.account_budget import (
    AccountBudgetError,
    PurchaseAccountBudget,
    purchase_account_budget,
)
from susqali.execution.intent_store import DurableIntent, IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderFill, OrderState, OrderStatus
from susqali.execution.purchase_ledger import PurchaseLedgerError
from susqali.execution.state_store import PositionRecord
from susqali.risk.portfolio import ContractSide
from tests.integration.test_durable_order_recovery import PROVENANCE, command
from tests.unit.test_purchase_ledger import (
    EXCHANGE,
    FILLED,
    MARKET,
    NOW,
    OBSERVED,
    TID,
    fill,
    order,
    seed,
    trade,
)


def intent(*, full: bool = False, unknown: bool = False) -> DurableIntent:
    state = OrderState(
        Identifier("local-one"),
        Quantity(4),
        OrderStatus.FILLED if full else OrderStatus.PARTIALLY_FILLED,
        Quantity(4 if full else 3),
        Identifier("1"),
        (OrderFill(Identifier("1"), Quantity(4 if full else 3)),),
    )
    if unknown:
        state = replace(state, status=OrderStatus.UNKNOWN, uncertain_from=state.status)
    return DurableIntent(
        4,
        replace(command(), tournament_id=Identifier(TID)),
        PROVENANCE,
        NOW - timedelta(seconds=1),
        FILLED,
        state,
    )


def budget(*, item: DurableIntent | None = None, fault: str = "") -> object:
    item = item or intent()
    full = item.state.status is OrderStatus.FILLED
    quantity = Decimal(4 if full else 3)
    cost = quantity * Decimal(".42")
    row = replace(order(), reported_quantity=Decimal(4 if full else 1), open=not full)
    f = replace(fill(), signed_quantity=quantity)
    t = replace(trade(), quantity=quantity)
    positions: tuple[PositionRecord, ...] = (
        PositionRecord(EXCHANGE, MARKET, ContractSide.YES, quantity, cost),
    )
    if fault == "cash":
        cost += Decimal(".01")
    if fault == "position":
        positions = ()
    if fault == "limit":
        row = replace(row, price=Decimal(".43"))
    if fault == "missing":
        item = replace(item, state=replace(item.state, venue_order_id=Identifier("2")))
    if fault == "fills":
        item = replace(
            item, state=replace(item.state, fills=(OrderFill(Identifier("2"), Quantity(3)),))
        )
    return purchase_account_budget(
        (seed(), t),
        (row,),
        (f,),
        (item,),
        tournament_id=TID,
        observed_at=OBSERVED,
        reported_balance=Decimal(100) - cost,
        reported_positions=positions,
        projection_sequence=10,
    )


def test_open_remainder_smaller_than_filled_quantity_is_valid_and_reserved() -> None:
    proof = budget()
    assert proof.reserved_cash == Decimal(".42")  # type: ignore[attr-defined]
    assert proof.available_cash == Decimal("98.32")  # type: ignore[attr-defined]
    assert not proof.unresolved_orders and not proof.order_submission_available  # type: ignore[attr-defined]
    assert "98.32" not in repr(proof)


def test_confirmed_full_fill_releases_hold_only_with_matching_account_fills() -> None:
    proof = budget(item=intent(full=True))
    assert proof.reserved_cash == 0 and proof.available_cash == Decimal("98.32")  # type: ignore[attr-defined]
    assert proof.snapshot.orders[0].status is OrderStatus.FILLED  # type: ignore[attr-defined]


def test_unknown_retains_original_notional_even_when_account_includes_partial_fill() -> None:
    proof = budget(item=intent(unknown=True))
    assert proof.reserved_cash == Decimal("1.68")  # type: ignore[attr-defined]
    assert proof.available_cash == Decimal("97.06") and proof.unresolved_orders  # type: ignore[attr-defined]


@pytest.mark.parametrize("fault", ["cash", "position", "limit", "missing", "fills"])
def test_mismatches_never_release_or_produce_budget(fault: str) -> None:
    with pytest.raises(AccountBudgetError):
        budget(fault=fault)


@pytest.mark.parametrize(
    "status",
    [OrderStatus.RISK_APPROVED, OrderStatus.SUBMITTED, OrderStatus.UNKNOWN, OrderStatus.REJECTED],
)
def test_unlinked_pending_or_rejected_command_never_releases_cash(status: OrderStatus) -> None:
    item = replace(intent(), state=OrderState(Identifier("local-one"), Quantity(4), status))
    proof = purchase_account_budget(
        (seed(),),
        (),
        (),
        (item,),
        tournament_id=TID,
        observed_at=OBSERVED,
        reported_balance=Decimal(100),
        reported_positions=(),
        projection_sequence=0,
    )
    assert proof.reserved_cash == Decimal("1.68") and proof.available_cash == Decimal("98.32")


def test_unlinked_venue_order_and_missing_terminal_evidence_fail_closed() -> None:
    with pytest.raises(AccountBudgetError, match="unlinked"):
        purchase_account_budget(
            (seed(), trade()),
            (order(),),
            (fill(),),
            (),
            tournament_id=TID,
            observed_at=OBSERVED,
            reported_balance=Decimal("98.74"),
            reported_positions=(
                PositionRecord(EXCHANGE, MARKET, ContractSide.YES, Decimal(3), Decimal("1.26")),
            ),
            projection_sequence=10,
        )
    with pytest.raises(AccountBudgetError, match="lifecycle"):
        budget(item=replace(intent(), state=replace(intent().state, status=OrderStatus.CANCELLED)))


@given(st.integers(min_value=1, max_value=200), st.integers(min_value=1, max_value=199))
def test_reservations_never_exceed_proven_cash(quantity: int, ticks: int) -> None:
    cmd = replace(
        command(),
        quantity=Quantity(quantity),
        limit_price=Price(ticks * 5000),
        tournament_id=Identifier(TID),
    )
    item = replace(
        intent(),
        command=cmd,
        state=OrderState(Identifier("local-one"), Quantity(quantity), OrderStatus.RISK_APPROVED),
    )
    assert cmd.limit_price is not None
    notional = cmd.limit_price.cost(cmd.quantity)

    def calculate() -> PurchaseAccountBudget:
        return purchase_account_budget(
            (seed(),),
            (),
            (),
            (item,),
            tournament_id=TID,
            observed_at=OBSERVED,
            reported_balance=Decimal(100),
            reported_positions=(),
            projection_sequence=0,
        )

    if notional > 100:
        with pytest.raises(AccountBudgetError, match="over_reserved"):
            calculate()
    else:
        proof = calculate()
        assert proof.available_cash + proof.reserved_cash == Decimal(100)
        assert proof.reserved_cash == notional and proof.available_cash >= 0


def test_caller_decimal_context_cannot_change_cash_holds() -> None:
    expected = budget()
    with localcontext(Context(prec=2, traps=[Inexact])):
        # Fixture itself does not multiply in the caller context.
        actual = purchase_account_budget(
            (seed(), trade()),
            (replace(order(), reported_quantity=Decimal(1), open=True),),
            (fill(),),
            (intent(),),
            tournament_id=TID,
            observed_at=OBSERVED,
            reported_balance=Decimal("98.74"),
            reported_positions=(
                PositionRecord(EXCHANGE, MARKET, ContractSide.YES, Decimal(3), Decimal("1.26")),
            ),
            projection_sequence=10,
        )
    assert actual == expected


def test_closed_only_purchase_default_is_preserved() -> None:
    from susqali.execution.purchase_ledger import reconstruct_purchases

    with pytest.raises(PurchaseLedgerError, match="open_or_foreign"):
        reconstruct_purchases(
            (seed(), trade()),
            (replace(order(), open=True),),
            (fill(),),
            tournament_id=TID,
            observed_at=OBSERVED,
        )


@pytest.mark.parametrize("unknown", [False, True])
def test_admission_resize_releases_only_verified_open_remainder(unknown: bool) -> None:
    original = intent(unknown=unknown)
    resized = replace(
        original,
        command=replace(original.command, quantity=Quantity(10)),
        state=replace(
            original.state, requested_quantity=Quantity(10), accepted_quantity=Quantity(4)
        ),
    )
    proof = budget(item=resized)
    assert proof.reserved_cash == (Decimal("4.20") if unknown else Decimal(".42"))  # type: ignore[attr-defined]


def test_partial_cancellation_releases_only_after_matching_receipt_and_fills() -> None:
    from susqali.adapters.susq.account import ReadFill, ReadOrder
    from susqali.adapters.susq.receipts import CancellationReceipt
    from susqali.execution.account_budget import PurchaseAccountBudget
    from susqali.execution.purchase_ledger import reconstruct_purchases

    current = intent()
    cancelled = replace(
        current,
        state=replace(current.state, status=OrderStatus.CANCELLED),
        cancellation_receipt=CancellationReceipt(1, TID, FILLED),
    )
    rows: tuple[ReadOrder, ...] = (replace(order(), reported_quantity=Decimal(4)),)
    fills: tuple[ReadFill, ...] = (fill(),)
    ledger = reconstruct_purchases(
        (seed(), trade()), rows, fills, tournament_id=TID, observed_at=OBSERVED
    )
    proof: PurchaseAccountBudget = purchase_account_budget(
        (seed(), trade()),
        rows,
        fills,
        (cancelled,),
        tournament_id=TID,
        observed_at=OBSERVED,
        reported_balance=ledger.balance,
        reported_positions=ledger.positions,
        projection_sequence=10,
    )
    assert proof.reserved_cash == 0 and proof.available_cash == ledger.balance
    with pytest.raises(AccountBudgetError, match="lifecycle"):
        purchase_account_budget(
            (seed(), trade()),
            rows,
            fills,
            (replace(cancelled, cancellation_receipt=None),),
            tournament_id=TID,
            observed_at=OBSERVED,
            reported_balance=ledger.balance,
            reported_positions=ledger.positions,
            projection_sequence=10,
        )


@pytest.mark.parametrize(
    "fault",
    [
        "scope",
        "sell",
        "market",
        "quantity",
        "future",
        "identity",
        "duplicate_identity",
        "duplicate_local",
        "sequence",
    ],
)
def test_invalid_journal_evidence_fails_closed(fault: str) -> None:
    from susqali.execution.susq_orders import OrderAction

    item = intent()
    items: tuple[DurableIntent, ...] = (item,)
    sequence = 10
    if fault == "scope":
        items = (replace(item, command=replace(item.command, tournament_id=None)),)
    elif fault == "sell":
        items = (replace(item, command=replace(item.command, action=OrderAction.SELL)),)
    elif fault == "market":
        items = (replace(item, command=replace(item.command, limit_price=None)),)
    elif fault == "quantity":
        items = (replace(item, command=replace(item.command, quantity=Quantity(5))),)
    elif fault == "future":
        items = (replace(item, updated_at=OBSERVED + timedelta(seconds=1)),)
    elif fault == "identity":
        items = (replace(item, state=replace(item.state, venue_order_id=Identifier("01"))),)
    elif fault == "duplicate_identity":
        items = (item, replace(item, state=replace(item.state, order_id=Identifier("other"))))
    elif fault == "duplicate_local":
        items = (item, item)
    else:
        sequence = -1
    with pytest.raises(AccountBudgetError):
        purchase_account_budget(
            (seed(), trade()),
            (replace(order(), open=True, reported_quantity=Decimal(1)),),
            (fill(),),
            items,
            tournament_id=TID,
            observed_at=OBSERVED,
            reported_balance=Decimal("98.74"),
            reported_positions=(
                PositionRecord(EXCHANGE, MARKET, ContractSide.YES, Decimal(3), Decimal("1.26")),
            ),
            projection_sequence=sequence,
        )


@pytest.mark.parametrize(
    "fault", ["missing", "changed_id", "lost_fill", "changed_quantity", "stale"]
)
def test_previous_account_evidence_cannot_be_erased(fault: str) -> None:
    from susqali.execution.state_store import AccountSnapshot

    prior = intent().state
    if fault == "missing":
        prior = replace(prior, order_id=Identifier("different"))
    elif fault == "changed_id":
        prior = replace(prior, venue_order_id=Identifier("2"))
    elif fault == "lost_fill":
        prior = replace(prior, fills=(OrderFill(Identifier("old-fill"), Quantity(3)),))
    elif fault == "changed_quantity":
        prior = replace(prior, requested_quantity=Quantity(5))
    snapshot = AccountSnapshot(
        OBSERVED + timedelta(seconds=1) if fault == "stale" else NOW, Decimal(100), (), (prior,)
    )
    with pytest.raises(AccountBudgetError, match="prior_"):
        purchase_account_budget(
            (seed(), trade()),
            (replace(order(), open=True, reported_quantity=Decimal(1)),),
            (fill(),),
            (intent(),),
            tournament_id=TID,
            observed_at=OBSERVED,
            reported_balance=Decimal("98.74"),
            reported_positions=(
                PositionRecord(EXCHANGE, MARKET, ContractSide.YES, Decimal(3), Decimal("1.26")),
            ),
            projection_sequence=10,
            previous_snapshot=snapshot,
        )


def test_immutable_journal_view_replays_after_restart_and_detects_corruption(
    tmp_path: Path,
) -> None:
    import sqlite3
    from contextlib import closing

    path = tmp_path / "intent.sqlite3"
    store = SQLiteIntentStore(path)
    assert store.all() == ()
    first = store.register(Identifier("z-last"), command(), PROVENANCE, at=NOW)
    second = store.register(
        Identifier("a-first"),
        replace(command(), idempotency_key=type(command().idempotency_key)("other-key")),
        PROVENANCE,
        at=NOW,
    )
    assert SQLiteIntentStore(path).all() == (second, first)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE order_intent_events SET sha='corrupt' WHERE revision=1")
        connection.commit()
    with pytest.raises(IntentStoreError, match="integrity"):
        store.all()
