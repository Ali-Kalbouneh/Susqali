from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, Inexact, localcontext

import pytest

from susqali.adapters.susq.account import ReadFill, ReadOrder
from susqali.adapters.susq.economic import EconomicEntry
from susqali.domain.values import Identifier
from susqali.execution.purchase_ledger import PurchaseLedgerError, reconstruct_purchases
from susqali.risk.portfolio import ContractSide

NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
FILLED = NOW + timedelta(seconds=1)
OBSERVED = NOW + timedelta(seconds=2)
TID = "bda92870-621e-47b0-bc3c-3602c5c26f55"
EXCHANGE, MARKET = Identifier("36"), Identifier("318")


def seed() -> EconomicEntry:
    return EconomicEntry(
        "opening", "deposit", NOW, Decimal(0), None, Decimal(100), "OPENING_BALANCE", None, None
    )


def order() -> ReadOrder:
    return ReadOrder(1, EXCHANGE, "yes", "buy", Decimal(10), Decimal("0.42"), False, NOW, None, TID)


def fill() -> ReadFill:
    return ReadFill(1, 1, EXCHANGE, MARKET, Decimal("0.42"), Decimal(3), "yes", FILLED)


def trade() -> EconomicEntry:
    return EconomicEntry(
        "trade-1",
        "trade",
        FILLED,
        Decimal(3),
        Decimal("0.42"),
        None,
        "TRADE_BUY",
        "BUY",
        None,
        EXCHANGE,
        MARKET,
    )


def reconstruct(
    entries: tuple[EconomicEntry, ...] | None = None,
    orders: tuple[ReadOrder, ...] | None = None,
    fills: tuple[ReadFill, ...] | None = None,
) -> object:
    return reconstruct_purchases(
        entries if entries is not None else (seed(), trade()),
        orders if orders is not None else (order(),),
        fills if fills is not None else (fill(),),
        tournament_id=TID,
        observed_at=OBSERVED,
    )


def test_closed_partial_purchase_has_independent_cash_and_cost_basis() -> None:
    ledger = reconstruct_purchases(
        (trade(), seed()), (order(),), (fill(),), tournament_id=TID, observed_at=OBSERVED
    )
    assert ledger.balance == Decimal("98.74")
    assert len(ledger.positions) == 1
    position = ledger.positions[0]
    assert position.quantity == Decimal(3) and position.cost_basis == Decimal("1.26")
    assert position.side is ContractSide.YES
    assert ledger.snapshot(OBSERVED).orders == ()
    assert "98.74" not in repr(ledger)
    # The cancelled order's reported size is not a request-size authority.
    assert not hasattr(ledger, "requested_quantity")


@pytest.mark.parametrize("economic_price", [Decimal("0.3"), Decimal("0.7")])
def test_no_purchase_cash_uses_documented_yes_denominated_fill(economic_price: Decimal) -> None:
    ledger = reconstruct_purchases(
        (seed(), replace(trade(), quantity=Decimal(-2), price=economic_price)),
        (replace(order(), side="no"),),
        (replace(fill(), signed_quantity=Decimal(-2), price=Decimal("0.3"), side="no"),),
        tournament_id=TID,
        observed_at=OBSERVED,
    )
    assert ledger.balance == Decimal("98.6") and ledger.positions[0].cost_basis == Decimal("1.4")
    assert ledger.positions[0].side is ContractSide.NO


def test_multiple_fill_purchases_are_complete_and_order_independent() -> None:
    other_fill = replace(fill(), fill_id=2, signed_quantity=Decimal(2), price=Decimal("0.45"))
    other_trade = replace(trade(), event_id="trade-2", quantity=Decimal(2), price=Decimal("0.45"))
    a = reconstruct_purchases(
        (seed(), trade(), other_trade),
        (order(),),
        (fill(), other_fill),
        tournament_id=TID,
        observed_at=OBSERVED,
    )
    b = reconstruct_purchases(
        (other_trade, trade(), seed()),
        (order(),),
        (other_fill, fill()),
        tournament_id=TID,
        observed_at=OBSERVED,
    )
    assert a == b and a.balance == Decimal("97.84") and a.positions[0].quantity == Decimal(5)
    assert a.positions[0].cost_basis == Decimal("2.16")


@pytest.mark.parametrize(
    "case",
    [
        "open",
        "foreign",
        "sell",
        "missing_order",
        "duplicate_order",
        "duplicate_fill",
        "duplicate_entry",
        "missing_entry",
        "missing_seed",
        "future",
        "advance",
        "component",
        "fee",
        "opposite",
        "reported_quantity",
        "wrong_market",
        "wrong_price",
        "fill_time",
        "fill_side",
        "zero_fill",
        "unknown_price",
        "negative_cash",
    ],
)
def test_incomplete_or_unsupported_activity_cannot_form_a_purchase_proof(case: str) -> None:
    entries: tuple[EconomicEntry, ...] = (seed(), trade())
    orders: tuple[ReadOrder, ...] = (order(),)
    fills: tuple[ReadFill, ...] = (fill(),)
    if case == "open":
        orders = (replace(order(), open=True),)
    elif case == "foreign":
        orders = (replace(order(), tournament_id=None),)
    elif case == "sell":
        orders = (replace(order(), action="sell"),)
    elif case == "missing_order":
        fills = (replace(fill(), order_id=None),)
    elif case == "duplicate_order":
        orders = (order(), order())
    elif case == "duplicate_fill":
        fills = (fill(), fill())
    elif case == "duplicate_entry":
        entries = (seed(), trade(), trade())
    elif case == "missing_entry":
        entries = (seed(),)
    elif case == "missing_seed":
        entries = (trade(),)
    elif case == "future":
        entries = (seed(), replace(trade(), at=OBSERVED + timedelta(seconds=1)))
    elif case == "advance":
        entries = (replace(seed(), outstanding_advance=Decimal(1)), trade())
    elif case == "component":
        entries = (seed(), replace(trade(), component_id="36-37"))
    elif case == "fee":
        entries = (seed(), replace(trade(), kind="fee"))
    elif case == "opposite":
        orders = (order(), replace(order(), order_id=2, side="no"))
        fills = (
            fill(),
            replace(fill(), fill_id=2, order_id=2, side="no", signed_quantity=Decimal(-3)),
        )
        entries = (seed(), trade(), replace(trade(), event_id="trade-2", quantity=Decimal(-3)))
    elif case == "reported_quantity":
        orders = (replace(order(), reported_quantity=Decimal(2)),)
    elif case == "wrong_market":
        entries = (seed(), replace(trade(), market_id=Identifier("319")))
    elif case == "wrong_price":
        entries = (seed(), replace(trade(), price=Decimal(".43")))
    elif case == "fill_time":
        fills = (replace(fill(), filled_at=NOW - timedelta(seconds=1)),)
    elif case == "fill_side":
        fills = (replace(fill(), side="no"),)
    elif case == "zero_fill":
        fills = (replace(fill(), signed_quantity=Decimal(0)),)
    elif case == "unknown_price":
        fills = (replace(fill(), price=None),)
    elif case == "negative_cash":
        entries = (replace(seed(), amount=Decimal(1)), trade())
    with pytest.raises(PurchaseLedgerError) as error:
        reconstruct(entries, orders, fills)
    assert str(error.value).startswith("purchase_ledger_")
    assert TID not in str(error.value)


def test_seed_only_and_closed_unfilled_orders_do_not_create_positions() -> None:
    ledger = reconstruct_purchases(
        (seed(),), (order(),), (), tournament_id=TID, observed_at=OBSERVED
    )
    assert ledger.balance == Decimal(100) and ledger.positions == ()


def test_financial_arithmetic_is_exact_under_hostile_decimal_context() -> None:
    context = Context(prec=3)
    context.traps[Inexact] = True
    with localcontext(context):
        ledger = reconstruct_purchases(
            (
                seed(),
                replace(trade(), quantity=Decimal(".3"), price=Decimal(".419833333333333333")),
            ),
            (order(),),
            (replace(fill(), signed_quantity=Decimal(".3"), price=Decimal(".419833333333333333")),),
            tournament_id=TID,
            observed_at=OBSERVED,
        )
    assert ledger.positions[0].cost_basis == Decimal("0.1259499999999999999")
    assert ledger.balance == Decimal("99.8740500000000000001")


def test_ambiguous_no_trade_cannot_be_matched_arbitrarily() -> None:
    fills = tuple(
        replace(fill(), fill_id=i, signed_quantity=Decimal(-1), side="no", price=p)
        for i, p in [(1, Decimal(".3")), (2, Decimal(".7"))]
    )
    entries = (
        seed(),
        *(
            replace(trade(), event_id=str(i), quantity=Decimal(-1), price=p)
            for i, p in [(1, Decimal(".3")), (2, Decimal(".7"))]
        ),
    )
    with pytest.raises(PurchaseLedgerError):
        reconstruct(entries, (replace(order(), side="no"),), fills)


@pytest.mark.parametrize("label", ["YES", "NO"])
@pytest.mark.parametrize("side", ["yes", "no"])
def test_trade_outcome_label_does_not_override_signed_fill_side(label: str, side: str) -> None:
    quantity = Decimal(3) if side == "yes" else Decimal(-3)
    ledger = reconstruct_purchases(
        (seed(), replace(trade(), settlement_option=label, quantity=quantity)),
        (replace(order(), side=side),),
        (replace(fill(), side=side, signed_quantity=quantity),),
        tournament_id=TID,
        observed_at=OBSERVED,
    )
    cost = Decimal("1.26") if side == "yes" else Decimal("1.74")
    assert ledger.balance == Decimal(100) - cost
    assert ledger.positions[0].side.value == side and ledger.positions[0].cost_basis == cost


def test_unknown_trade_outcome_label_still_fails_closed() -> None:
    with pytest.raises(PurchaseLedgerError, match="activity_unsupported"):
        reconstruct(entries=(seed(), replace(trade(), settlement_option="unknown")))
