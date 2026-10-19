"""Join complete purchase evidence to durable intents and conservative cash holds.

This is a pure calculation. Bracketed reads, persistence and single-writer admission
belong to the caller; a result grants no order submission authority.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Context, Decimal, localcontext

from susqali.adapters.susq.account import ReadFill, ReadOrder
from susqali.adapters.susq.economic import EconomicEntry
from susqali.adapters.susq.order_reads import OrderFillRecord, OrderReadWitness
from susqali.domain.values import Identifier, utc
from susqali.execution.cash_admission import share_hold
from susqali.execution.intent_store import DurableIntent, IntentStoreError, recovery_snapshot
from susqali.execution.orders import OrderStatus
from susqali.execution.purchase_ledger import reconstruct_purchases
from susqali.execution.state_store import AccountSnapshot, PositionRecord
from susqali.execution.susq_orders import OrderAction


class AccountBudgetError(ValueError):
    """Fixed classifications only; account amounts and identifiers remain private."""


@dataclass(frozen=True, slots=True, repr=False)
class CashReservation:
    local_id: Identifier
    amount: Decimal


@dataclass(frozen=True, slots=True, repr=False)
class PurchaseAccountBudget:
    snapshot: AccountSnapshot
    intents: tuple[DurableIntent, ...]
    reservations: tuple[CashReservation, ...]
    reserved_cash: Decimal
    available_cash: Decimal
    unresolved_orders: bool
    order_submission_available: bool = False


_UNRESOLVED = frozenset(
    {
        OrderStatus.SUBMITTED,
        OrderStatus.CANCEL_REQUESTED,
        OrderStatus.UNKNOWN,
        OrderStatus.RECONCILIATION_REQUIRED,
    }
)
_TERMINAL = frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.EXPIRED})


def purchase_account_budget(
    entries: tuple[EconomicEntry, ...],
    orders: tuple[ReadOrder, ...],
    fills: tuple[ReadFill, ...],
    intents: tuple[DurableIntent, ...],
    *,
    tournament_id: str,
    observed_at: datetime,
    reported_balance: Decimal,
    reported_positions: tuple[PositionRecord, ...],
    projection_sequence: int,
    previous_snapshot: AccountSnapshot | None = None,
    allow_sales: bool = False,
) -> PurchaseAccountBudget:
    """Prove bounded single-side BUY cash and positions, then compute local holds.

    Every venue order must have exactly one original durable command. Known fills
    must match journal identities and quantities, and terminal states require their
    explicit lifecycle evidence. Unresolved and unsent commands retain the entire
    original limit notional. Rejected commands without definitive venue evidence
    also retain this hold. Complete account cash already includes executed fills.
    """
    observed_at = utc(observed_at)
    if (
        type(allow_sales) is not bool
        or type(intents) is not tuple
        or len(intents) > 10000
        or any(not isinstance(item, DurableIntent) for item in intents)
        or len({item.state.order_id for item in intents}) != len(intents)
        or type(projection_sequence) is not int
        or not 0 <= projection_sequence < 2**63
    ):
        raise AccountBudgetError("account_budget_journal_invalid")
    intents = tuple(sorted(intents, key=lambda item: item.state.order_id.value))
    if previous_snapshot is not None:
        current = {item.state.order_id: item.state for item in intents}
        if previous_snapshot.captured_at > observed_at:
            raise AccountBudgetError("account_budget_prior_state_stale")
        for prior in previous_snapshot.orders:
            state = current.get(prior.order_id)
            if (
                state is None
                or state.requested_quantity != prior.requested_quantity
                or (
                    prior.venue_order_id is not None
                    and state.venue_order_id != prior.venue_order_id
                )
                or not set(prior.fills) <= set(state.fills)
                or (
                    prior.accepted_quantity is not None
                    and state.accepted_quantity != prior.accepted_quantity
                )
                or (prior.status in _TERMINAL and state.status is not prior.status)
            ):
                raise AccountBudgetError("account_budget_prior_order_conflict")
    venue: dict[int, DurableIntent] = {}
    for intent in intents:
        command, state = intent.command, intent.state
        if (
            command.action not in (OrderAction.BUY, OrderAction.SELL)
            or (command.action is OrderAction.SELL and not allow_sales)
            or command.limit_price is None
            or command.tournament_id is None
            or command.tournament_id.value != tournament_id
            or command.quantity != state.requested_quantity
            or intent.updated_at > observed_at
            or intent.prepared_at > intent.updated_at
        ):
            raise AccountBudgetError("account_budget_command_unsupported")
        if type(intent.abandoned_before_submission) is not bool or (
            intent.abandoned_before_submission and not intent.unsent_abandonment_verified
        ):
            raise AccountBudgetError("account_budget_abandonment_invalid")
        if state.venue_order_id is not None:
            identity = state.venue_order_id.value
            if not identity.isascii() or not identity.isdecimal() or str(int(identity)) != identity:
                raise AccountBudgetError("account_budget_venue_identity_invalid")
            order_id = int(identity)
            if not 0 < order_id < 2**63 or order_id in venue:
                raise AccountBudgetError("account_budget_venue_identity_invalid")
            venue[order_id] = intent
        elif state.fills or state.status in _TERMINAL:
            raise AccountBudgetError("account_budget_unlinked_fills")
    ledger = reconstruct_purchases(
        entries,
        orders,
        fills,
        tournament_id=tournament_id,
        observed_at=observed_at,
        allow_open_orders=True,
        allow_sales=allow_sales,
    )
    observed = AccountSnapshot(observed_at, reported_balance, reported_positions, ())
    if observed.balance != ledger.balance or observed.positions != ledger.positions:
        raise AccountBudgetError("account_budget_cash_or_positions_mismatch")
    if {order.order_id for order in orders} != set(venue):
        raise AccountBudgetError("account_budget_order_history_unlinked")
    with localcontext(Context(prec=80)):
        for order in orders:
            intent = venue[order.order_id]
            state = intent.state
            records = tuple(
                OrderFillRecord(f.fill_id, f.price, f.signed_quantity, f.side, f.filled_at)
                for f in fills
                if f.order_id == order.order_id
            )
            total = sum((f.signed_quantity for f in records), Decimal(0))
            if any(f.price is None for f in records):
                raise AccountBudgetError("account_budget_fill_price_missing")
            weighted = sum(
                (f.signed_quantity * f.price for f in records if f.price is not None), Decimal(0)
            )
            witness = OrderReadWitness(
                order,
                records,
                total,
                weighted / total if total else None,
                projection_sequence,
                observed_at,
            )
            unresolved = replace(
                intent,
                state=replace(
                    state,
                    status=OrderStatus.UNKNOWN,
                    uncertain_from=state.uncertain_from or state.status,
                ),
            )
            try:
                recovered = recovery_snapshot(unresolved, witness, at=observed_at)
            except IntentStoreError:
                raise AccountBudgetError("account_budget_lifecycle_conflict") from None
            if (
                recovered is None
                or recovered.filled_quantity != state.filled_quantity
                or set(recovered.fills) != set(state.fills)
                or (state.status not in _UNRESOLVED and recovered.status is not state.status)
            ):
                raise AccountBudgetError("account_budget_lifecycle_conflict")
        reservations = []
        for intent in intents:
            state, command = intent.state, intent.command
            assert command.limit_price is not None
            if intent.abandoned_before_submission:
                reservations.append(CashReservation(state.order_id, Decimal(0)))
                continue
            remaining = Decimal(state.requested_quantity.units)
            if state.status in _TERMINAL:
                remaining = Decimal(0)
            elif state.status in (OrderStatus.ACKNOWLEDGED, OrderStatus.PARTIALLY_FILLED):
                remaining = Decimal(state.executable_quantity.units) - Decimal(
                    state.filled_quantity.units
                )
            reservations.append(
                CashReservation(
                    state.order_id,
                    (
                        command.limit_price.decimal() * remaining
                        if command.action is OrderAction.BUY
                        else Decimal(0)
                    )
                    + (
                        intent.cash_admission.fee_reserve
                        if intent.cash_admission is not None
                        else Decimal(0)
                    ),
                )
            )
        reserved = sum((hold.amount for hold in reservations), Decimal(0))
        shares: dict[tuple[Identifier, str], Decimal] = {}
        for intent in intents:
            key = intent.command.exchange_id, intent.command.side.value
            shares[key] = shares.get(key, Decimal(0)) + share_hold(intent)
        if any(
            amount
            > sum(
                (
                    p.quantity
                    for p in ledger.positions
                    if p.exchange_id == key[0] and p.side.value == key[1]
                ),
                Decimal(0),
            )
            for key, amount in shares.items()
        ):
            raise AccountBudgetError("account_budget_shares_over_reserved")
        if reserved > ledger.balance:
            raise AccountBudgetError("account_budget_cash_over_reserved")
        return PurchaseAccountBudget(
            AccountSnapshot(
                observed_at,
                ledger.balance,
                ledger.positions,
                tuple(intent.state for intent in intents),
            ),
            intents,
            tuple(reservations),
            reserved,
            ledger.balance - reserved,
            any(intent.state.status in _UNRESOLVED for intent in intents),
        )
