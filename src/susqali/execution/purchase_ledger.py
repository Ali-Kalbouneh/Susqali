"""Independent purchase cash/position proof; never an order-lifecycle authority."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, localcontext

from susqali.adapters.susq.account import ReadFill, ReadOrder
from susqali.adapters.susq.economic import EconomicEntry
from susqali.domain.values import Identifier, utc
from susqali.execution.state_store import AccountSnapshot, PositionRecord
from susqali.risk.portfolio import ContractSide


class PurchaseLedgerError(ValueError):
    """Fixed classifications only; account identifiers and amounts are private."""


@dataclass(frozen=True, slots=True, repr=False)
class PurchaseLedger:
    balance: Decimal
    positions: tuple[PositionRecord, ...]

    def snapshot(self, at: datetime) -> AccountSnapshot:
        return AccountSnapshot(at, self.balance, self.positions, ())

    @property
    def total_cost_basis(self) -> Decimal:
        with localcontext(Context(prec=80)):
            return sum((p.cost_basis for p in self.positions), Decimal(0))


def _number(value: object, *, nonnegative: bool = False, price: bool = False) -> Decimal:
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or (nonnegative and value < 0)
        or (price and not 0 <= value <= 1)
        or len(value.as_tuple().digits) > 36
        or not -18 <= value.adjusted() <= 18
    ):
        raise PurchaseLedgerError("purchase_ledger_number_invalid")
    return value


def reconstruct_purchases(
    entries: tuple[EconomicEntry, ...],
    orders: tuple[ReadOrder, ...],
    fills: tuple[ReadFill, ...],
    *,
    tournament_id: str,
    observed_at: datetime,
    allow_open_orders: bool = False,
) -> PurchaseLedger:
    """Rebuild single-side purchases from complete histories supplied by the reader.

    Fill prices are documented YES-denominated. Economic trade rows corroborate
    contract, time, quantity and price; an ambiguous NO-price match is rejected.
    Reported order quantity is NOT treated as original submission quantity.
    Pagination, freshness and stable repeated reads belong to the caller.
    """
    observed_at = utc(observed_at)
    if any(type(rows) is not tuple or len(rows) > 10000 for rows in (entries, orders, fills)):
        raise PurchaseLedgerError("purchase_ledger_history_invalid")
    if (
        not entries
        or any(not isinstance(e, EconomicEntry) for e in entries)
        or any(not isinstance(o, ReadOrder) for o in orders)
        or any(not isinstance(f, ReadFill) for f in fills)
        or len({e.event_id for e in entries}) != len(entries)
        or len({o.order_id for o in orders}) != len(orders)
        or len({f.fill_id for f in fills}) != len(fills)
    ):
        raise PurchaseLedgerError("purchase_ledger_history_invalid")
    if type(allow_open_orders) is not bool:
        raise PurchaseLedgerError("purchase_ledger_history_invalid")
    if any((o.open and not allow_open_orders) or o.tournament_id != tournament_id for o in orders):
        raise PurchaseLedgerError("purchase_ledger_open_or_foreign_order")
    opening = tuple(e for e in entries if e.kind == "deposit")
    if len(opening) != 1:
        raise PurchaseLedgerError("purchase_ledger_opening_deposit_required")
    seed = opening[0]
    if (
        seed.transaction_type != "OPENING_BALANCE"
        or seed.amount is None
        or _number(seed.amount, nonnegative=True) < 0
        or _number(seed.quantity) != 0
        or seed.price is not None
        or seed.order_type is not None
        or seed.exchange_id is not None
        or seed.market_id is not None
        or seed.component_id is not None
        or seed.settlement_option is not None
        or seed.cost_basis is not None
        or seed.settlement_type is not None
    ):
        raise PurchaseLedgerError("purchase_ledger_opening_deposit_invalid")
    if any(utc(e.at) < utc(seed.at) or utc(e.at) > observed_at for e in entries):
        raise PurchaseLedgerError("purchase_ledger_event_time_invalid")
    if any(
        e.component_id is not None or e.outstanding_advance not in (None, Decimal(0))
        for e in entries
    ):
        raise PurchaseLedgerError("purchase_ledger_collateral_unsupported")
    trades = tuple(e for e in entries if e is not seed)
    if any(
        e.kind != "trade"
        or e.order_type != "BUY"
        or e.amount is not None
        or e.transaction_type not in (None, "TRADE_BUY")
        or e.exchange_id is None
        or e.market_id is None
        or e.price is None
        or e.settlement_option not in (None, "YES", "NO")
        or e.cost_basis is not None
        or e.settlement_type is not None
        for e in trades
    ):
        raise PurchaseLedgerError("purchase_ledger_activity_unsupported")
    if len(trades) != len(fills):
        raise PurchaseLedgerError("purchase_ledger_trade_fill_mismatch")
    order_map = {o.order_id: o for o in orders}
    with localcontext(Context(prec=80)):
        balance = seed.amount
        fingerprints: Counter[tuple[Identifier, Identifier, datetime, Decimal, Decimal]] = Counter()
        quantities: dict[tuple[Identifier, Identifier, ContractSide], Decimal] = {}
        costs: dict[tuple[Identifier, Identifier, ContractSide], Decimal] = {}
        sides: dict[Identifier, ContractSide] = {}
        markets: dict[Identifier, Identifier] = {}
        filled_by_order: dict[int, Decimal] = {}
        for fill in fills:
            order = order_map.get(fill.order_id) if fill.order_id is not None else None
            if (
                order is None
                or order.action != "buy"
                or order.side != fill.side
                or order.exchange_id != fill.exchange_id
                or utc(fill.filled_at) < utc(order.created_at)
                or utc(fill.filled_at) < utc(seed.at)
                or utc(fill.filled_at) > observed_at
                or fill.price is None
            ):
                raise PurchaseLedgerError("purchase_ledger_fill_order_mismatch")
            quantity = _number(fill.signed_quantity)
            price = _number(fill.price, price=True)
            if (
                quantity == 0
                or fill.side not in ("yes", "no")
                or (quantity > 0) != (fill.side == "yes")
            ):
                raise PurchaseLedgerError("purchase_ledger_fill_side_invalid")
            side = ContractSide.YES if quantity > 0 else ContractSide.NO
            if fill.exchange_id in sides and sides[fill.exchange_id] is not side:
                raise PurchaseLedgerError("purchase_ledger_netting_unsupported")
            if fill.exchange_id in markets and markets[fill.exchange_id] != fill.market_id:
                raise PurchaseLedgerError("purchase_ledger_contract_conflict")
            sides[fill.exchange_id], markets[fill.exchange_id] = side, fill.market_id
            key = fill.exchange_id, fill.market_id, side
            cost = abs(quantity) * (price if side is ContractSide.YES else 1 - price)
            quantities[key] = quantities.get(key, Decimal(0)) + abs(quantity)
            costs[key] = costs.get(key, Decimal(0)) + cost
            balance -= cost
            filled_by_order[order.order_id] = filled_by_order.get(order.order_id, Decimal(0)) + abs(
                quantity
            )
            fingerprints[
                (fill.exchange_id, fill.market_id, utc(fill.filled_at), quantity, price)
            ] += 1
        if any(
            _number(o.reported_quantity, nonnegative=True)
            < filled_by_order.get(o.order_id, Decimal(0))
            for o in orders
            if not o.open
        ):
            raise PurchaseLedgerError("purchase_ledger_reported_fill_conflict")
        for trade in trades:
            assert (
                trade.exchange_id is not None
                and trade.market_id is not None
                and trade.price is not None
            )
            quantity, price = _number(trade.quantity), _number(trade.price, price=True)
            candidates = {price, 1 - price} if quantity < 0 else {price}
            matches = [
                (trade.exchange_id, trade.market_id, utc(trade.at), quantity, candidate)
                for candidate in candidates
                if fingerprints[
                    (trade.exchange_id, trade.market_id, utc(trade.at), quantity, candidate)
                ]
                > 0
            ]
            if len(matches) != 1:
                raise PurchaseLedgerError("purchase_ledger_trade_fill_mismatch")
            fingerprints[matches[0]] -= 1
        if any(fingerprints.values()) or balance < 0:
            raise PurchaseLedgerError("purchase_ledger_balance_or_fill_conflict")
        positions = tuple(
            PositionRecord(
                exchange,
                market,
                side,
                quantities[(exchange, market, side)],
                costs[(exchange, market, side)],
            )
            for exchange, market, side in sorted(
                quantities, key=lambda k: (k[0].value, k[1].value, k[2].value)
            )
        )
        return PurchaseLedger(balance, positions)
