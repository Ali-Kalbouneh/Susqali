from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from susqali.adapters.susq.account import ReadFill, ReadOrder
from susqali.adapters.susq.economic import EconomicEntry
from susqali.execution.purchase_ledger import PurchaseLedgerError, reconstruct_purchases
from tests.unit.test_purchase_ledger import EXCHANGE, MARKET, NOW, TID, seed, trade


def history(
    side: str, sale_quantity: str = "3", sale_price: str = ".8"
) -> tuple[tuple[EconomicEntry, ...], tuple[ReadOrder, ...], tuple[ReadFill, ...]]:
    orders = []
    fills = []
    entries = [seed()]
    for i, (action, amount, effective) in enumerate(
        (("buy", "2", ".2"), ("buy", "2", ".6"), ("sell", sale_quantity, sale_price)), 1
    ):
        at = NOW + timedelta(seconds=i)
        quantity = Decimal(amount) * (1 if side == "yes" else -1)
        price = Decimal(effective)
        orders.append(
            ReadOrder(i, EXCHANGE, side, action, abs(quantity), price, False, at, None, TID)
        )
        fills.append(
            ReadFill(
                i, i, EXCHANGE, MARKET, price if side == "yes" else 1 - price, quantity, side, at
            )
        )
        entries.append(
            replace(
                trade(),
                event_id=f"trade-{i}",
                at=at,
                quantity=quantity,
                price=price,
                order_type=action.upper(),
                transaction_type="TRADE_" + action.upper(),
            )
        )
    return tuple(entries), tuple(orders), tuple(fills)


@pytest.mark.parametrize("side", ["yes", "no"])
def test_fifo_partial_sale_preserves_exact_remaining_basis_and_realized_pnl(side: str) -> None:
    entries, orders, fills = history(side)
    result = reconstruct_purchases(
        entries,
        orders,
        tuple(reversed(fills)),
        tournament_id=TID,
        observed_at=NOW + timedelta(seconds=10),
        allow_sales=True,
    )
    assert result.balance == Decimal("100.8")
    assert result.positions[0].quantity == 1
    assert result.positions[0].cost_basis == Decimal(".6")
    assert result.realized_pnl == Decimal("1.4")
    assert result.initial_balance == 100
    assert result.peak_equity_bound == Decimal("102.4")


@pytest.mark.parametrize("side", ["yes", "no"])
@pytest.mark.parametrize("sale_price,expected", [(".8", "101.6"), (".1", "98.8")])
def test_full_sale_closes_position_and_keeps_losses_in_history(
    side: str, sale_price: str, expected: str
) -> None:
    entries, orders, fills = history(side, "4", sale_price)
    result = reconstruct_purchases(
        entries,
        orders,
        fills,
        tournament_id=TID,
        observed_at=NOW + timedelta(seconds=10),
        allow_sales=True,
    )
    assert result.positions == ()
    assert result.balance == Decimal(expected)
    assert result.realized_pnl == Decimal(expected) - 100
    assert result.peak_equity_bound == Decimal("102.4")


@pytest.mark.parametrize("side", ["yes", "no"])
def test_sell_economic_position_delta_sign_is_corroborated_by_order_action(side: str) -> None:
    entries, orders, fills = history(side)
    changed = (*entries[:-1], replace(entries[-1], quantity=-entries[-1].quantity))
    assert reconstruct_purchases(
        changed,
        orders,
        fills,
        tournament_id=TID,
        observed_at=NOW + timedelta(seconds=10),
        allow_sales=True,
    ).balance == Decimal("100.8")


@pytest.mark.parametrize(
    "fault", ["oversell", "before_buy", "economic_action", "economic_price", "sales_disabled"]
)
def test_sale_mismatches_never_prove_cash_or_holdings(fault: str) -> None:
    entries, orders, fills = history("no", "5" if fault == "oversell" else "3")
    if fault == "before_buy":
        fills = (*fills[:-1], replace(fills[-1], filled_at=NOW - timedelta(seconds=1)))
    if fault == "economic_action":
        entries = (
            *entries[:-1],
            replace(entries[-1], order_type="BUY", transaction_type="TRADE_BUY"),
        )
    if fault == "economic_price":
        entries = (*entries[:-1], replace(entries[-1], price=Decimal(".7")))
    with pytest.raises(PurchaseLedgerError):
        reconstruct_purchases(
            entries,
            orders,
            fills,
            tournament_id=TID,
            observed_at=NOW + timedelta(seconds=10),
            allow_sales=fault != "sales_disabled",
        )


def test_cash_trade_replay_allows_new_side_only_after_full_close() -> None:
    entries, orders, fills = history("no", "4")
    at = NOW + timedelta(seconds=5)
    buy = ReadOrder(4, EXCHANGE, "yes", "buy", Decimal(1), Decimal(".3"), False, at, None, TID)
    f = ReadFill(4, 4, EXCHANGE, MARKET, Decimal(".3"), Decimal(1), "yes", at)
    e = replace(trade(), event_id="trade-4", at=at, quantity=Decimal(1), price=Decimal(".3"))
    result = reconstruct_purchases(
        (*entries, e),
        (*orders, buy),
        (*fills, f),
        tournament_id=TID,
        observed_at=NOW + timedelta(seconds=10),
        allow_sales=True,
    )
    assert len(result.positions) == 1 and result.positions[0].side.value == "yes"
    assert result.balance == Decimal("101.3")
