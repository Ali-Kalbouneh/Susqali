"""Bounded single-writer BUY cash admission; never permission to send an order."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Context, Decimal, localcontext
from typing import TYPE_CHECKING

from susqali.domain.values import utc
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import AccountSnapshot, StoredSnapshot
from susqali.execution.susq_orders import OrderAction, PlaceOrderCommand
from susqali.risk.engine import RiskLimits

if TYPE_CHECKING:
    from susqali.execution.intent_store import DurableIntent


class CashAdmissionError(ValueError):
    """Fixed classifications only; all account state remains private."""


@dataclass(frozen=True, slots=True, repr=False)
class CashAdmissionLimits:
    maximum_order_notional: Decimal
    maximum_gross_exposure: Decimal
    minimum_cash: Decimal
    maximum_outstanding_orders: int | None = None
    allow_sales: bool = False

    def __post_init__(self) -> None:
        RiskLimits(self.maximum_order_notional, self.maximum_gross_exposure, self.minimum_cash)
        if type(self.allow_sales) is not bool:
            raise CashAdmissionError("cash_admission_sales_policy_invalid")
        if self.maximum_outstanding_orders is not None and (
            type(self.maximum_outstanding_orders) is not int
            or not 1 <= self.maximum_outstanding_orders <= 10000
        ):
            raise CashAdmissionError("cash_admission_outstanding_limit_invalid")


@dataclass(frozen=True, slots=True, repr=False)
class CashAdmission:
    account_revision: int
    account_sha256: str
    limits: CashAdmissionLimits
    fee_reserve: Decimal
    order_notional: Decimal
    available_before: Decimal
    available_after: Decimal
    gross_after: Decimal


def cash_hold(intent: DurableIntent) -> Decimal:
    """Keep the same conservative reservation in account finance and admission."""
    if intent.unsent_abandonment_verified:
        return Decimal(0)
    if intent.state.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.EXPIRED):
        return (
            intent.cash_admission.fee_reserve if intent.cash_admission is not None else Decimal(0)
        )
    if intent.cash_admission is None or intent.command.limit_price is None:
        raise CashAdmissionError("cash_admission_prior_reservation_missing")
    if intent.command.action is OrderAction.SELL:
        return intent.cash_admission.fee_reserve
    with localcontext(Context(prec=80)):
        remaining = Decimal(intent.state.requested_quantity.units)
        if intent.state.status in (OrderStatus.ACKNOWLEDGED, OrderStatus.PARTIALLY_FILLED):
            remaining = Decimal(intent.state.executable_quantity.units) - Decimal(
                intent.state.filled_quantity.units
            )
        return intent.command.limit_price.decimal() * remaining + intent.cash_admission.fee_reserve


def share_hold(intent: DurableIntent) -> Decimal:
    """Reserve owned shares until a sale is terminal or proven unsent."""
    if intent.command.action is not OrderAction.SELL or intent.unsent_abandonment_verified:
        return Decimal(0)
    if intent.state.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.EXPIRED):
        return Decimal(0)
    if intent.state.status in (OrderStatus.ACKNOWLEDGED, OrderStatus.PARTIALLY_FILLED):
        return Decimal(intent.state.executable_quantity.units) - intent.state.filled_quantity.units
    return Decimal(intent.state.requested_quantity.units)


def assess_cash_admission(
    account: StoredSnapshot,
    account_sha256: str,
    intents: tuple[DurableIntent, ...],
    command: PlaceOrderCommand,
    limits: CashAdmissionLimits,
    fee_reserve: Decimal,
    *,
    at: datetime,
) -> CashAdmission:
    """Check fresh exact journal/account agreement and conservative gross caps.

    The caller must hold the database write lock and verify retained financial
    evidence. Portfolio/scenario risk, strategy promotion, mappings and execution
    approval are additional gates; this cash check does not establish them.
    """
    at = utc(at)
    if (
        not isinstance(limits, CashAdmissionLimits)
        or command.action not in (OrderAction.BUY, OrderAction.SELL)
        or (command.action is OrderAction.SELL and not limits.allow_sales)
        or command.limit_price is None
        or command.tournament_id is None
        or not isinstance(fee_reserve, Decimal)
    ):
        raise CashAdmissionError("cash_admission_command_unsupported")
    RiskLimits(fee_reserve, fee_reserve, Decimal(0))
    if not timedelta(0) <= at - account.snapshot.captured_at <= timedelta(seconds=5):
        raise CashAdmissionError("cash_admission_account_stale")
    expected = AccountSnapshot(
        account.snapshot.captured_at,
        account.snapshot.balance,
        account.snapshot.positions,
        tuple(item.state for item in intents),
    )
    if expected.orders != account.snapshot.orders:
        raise CashAdmissionError("cash_admission_journal_changed")
    if command.action is OrderAction.BUY and any(
        position.exchange_id == command.exchange_id
        and position.quantity > 0
        and position.side is not command.side
        for position in account.snapshot.positions
    ):
        # Opposite-side purchases can close existing lots through venue netting.
        # The purchase-only account proof cannot reconcile that economic path.
        raise CashAdmissionError("cash_admission_position_netting_unsupported")
    with localcontext(Context(prec=80)):
        held = Decimal(0)
        for item in intents:
            state, prior = item.state, item.command
            if state.status in (
                OrderStatus.SUBMITTED,
                OrderStatus.CANCEL_REQUESTED,
                OrderStatus.UNKNOWN,
                OrderStatus.RECONCILIATION_REQUIRED,
            ):
                raise CashAdmissionError("cash_admission_unresolved_order")
            if (
                prior.action not in (OrderAction.BUY, OrderAction.SELL)
                or (prior.action is OrderAction.SELL and not limits.allow_sales)
                or prior.limit_price is None
                or prior.tournament_id != command.tournament_id
            ):
                raise CashAdmissionError("cash_admission_existing_command_unsupported")
            if type(item.abandoned_before_submission) is not bool or (
                item.abandoned_before_submission and not item.unsent_abandonment_verified
            ):
                raise CashAdmissionError("cash_admission_abandonment_invalid")
            if item.abandoned_before_submission:
                continue
            if state.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.EXPIRED):
                # This purchase-only ledger does not prove fee settlement/refunds.
                held += cash_hold(item)
                continue
            if prior.exchange_id == command.exchange_id and prior.side is not command.side:
                raise CashAdmissionError("cash_admission_opposite_resting_order")
            if item.cash_admission is None:
                raise CashAdmissionError("cash_admission_prior_reservation_missing")
            held += cash_hold(item)
        available = account.snapshot.balance - held
        if (
            limits.maximum_outstanding_orders is not None
            and sum(
                item.state.status
                not in (
                    OrderStatus.FILLED,
                    OrderStatus.CANCELLED,
                    OrderStatus.EXPIRED,
                    OrderStatus.REJECTED,
                )
                for item in intents
            )
            >= limits.maximum_outstanding_orders
        ):
            raise CashAdmissionError("cash_admission_outstanding_cap")
        notional = command.limit_price.cost(command.quantity) + fee_reserve
        is_sale = command.action is OrderAction.SELL
        if is_sale:
            shares = sum(
                (
                    p.quantity
                    for p in account.snapshot.positions
                    if p.exchange_id == command.exchange_id and p.side is command.side
                ),
                Decimal(0),
            )
            committed = sum(
                (
                    share_hold(i)
                    for i in intents
                    if i.command.exchange_id == command.exchange_id
                    and i.command.side is command.side
                ),
                Decimal(0),
            )
            if Decimal(command.quantity.units) > shares - committed:
                raise CashAdmissionError("cash_admission_sale_not_backed")
        debit = fee_reserve if is_sale else notional
        after = available - debit
        gross = (
            sum((position.cost_basis for position in account.snapshot.positions), Decimal(0))
            + held
            + debit
        )
        if available < 0 or after < (Decimal(0) if is_sale else limits.minimum_cash):
            raise CashAdmissionError("cash_admission_insufficient_cash")
        if notional > limits.maximum_order_notional:
            raise CashAdmissionError("cash_admission_order_cap")
        if not is_sale and gross > limits.maximum_gross_exposure:
            raise CashAdmissionError("cash_admission_gross_cap")
        return CashAdmission(
            account.revision, account_sha256, limits, fee_reserve, notional, available, after, gross
        )
