"""Exact, deterministic fill scenarios for research; never contacts venues."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.events import MarketDataQuote
from susqali.domain.values import DomainError, Identifier, MarketKey, Price, Quantity, Venue, utc
from susqali.risk.portfolio import ContractSide
from susqali.strategy.timing import ExecutionStyle


class FillSimulationError(ValueError):
    """Invalid simulated order or execution evidence."""


class QueueModel(StrEnum):
    OPTIMISTIC = "optimistic"
    CONSERVATIVE = "conservative"


class FillStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    MISSED = "missed"


class FillReason(StrEnum):
    DATA_UNUSABLE = "quote_stale_unhealthy_or_invalid"
    MARKETABLE_DEPTH = "marketable_depth"
    MAKER_CROSSED_BOOK = "maker_limit_crossed_book_and_took_liquidity"
    LIMIT_NOT_MARKETABLE = "limit_not_marketable"
    NO_EXECUTABLE_BOOK = "no_executable_book"
    QUEUE_UNFILLED = "queue_unfilled"
    RESTING_VOLUME = "resting_volume_after_queue"


@dataclass(frozen=True, slots=True)
class SimulatedOrder:
    order_id: Identifier
    side: ContractSide
    style: ExecutionStyle
    limit_price: Price
    quantity: Quantity
    market: MarketKey
    venue_market_id: Identifier
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", utc(self.created_at))
        if not isinstance(self.market, MarketKey) or not isinstance(
            self.venue_market_id, Identifier
        ):
            raise FillSimulationError("Order requires canonical market identity")
        if not isinstance(self.order_id, Identifier):
            raise FillSimulationError("Simulated order identifier must be validated")
        if not isinstance(self.side, ContractSide) or not isinstance(self.style, ExecutionStyle):
            raise FillSimulationError("Simulated side and execution style must be typed")
        if self.style not in (ExecutionStyle.MAKER, ExecutionStyle.TAKER):
            raise FillSimulationError("Wait decisions cannot be submitted to the fill simulator")
        if not isinstance(self.limit_price, Price) or not isinstance(self.quantity, Quantity):
            raise FillSimulationError("Simulated price and quantity must be canonical")
        if self.quantity.units == 0:
            raise FillSimulationError("Simulated order quantity must be positive")


@dataclass(frozen=True, slots=True)
class RestingTradeEvidence:
    """Volume eligible to execute against this price after the order was resting."""

    eligible_volume: Decimal
    queue_ahead: Decimal
    order_id: Identifier
    observed_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, Identifier):
            raise FillSimulationError("Resting evidence must identify its order")
        object.__setattr__(self, "observed_at", utc(self.observed_at))
        for value in (self.eligible_volume, self.queue_ahead):
            exponent = value.as_tuple().exponent if isinstance(value, Decimal) else None
            if (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or value < 0
                or len(value.as_tuple().digits) > 36
                or not isinstance(exponent, int)
                or not -18 <= exponent <= 18
                or value.adjusted() > 18
            ):
                raise FillSimulationError("Queue and trade volumes must be bounded Decimals")


@dataclass(frozen=True, slots=True)
class FillResult:
    order_id: Identifier
    status: FillStatus
    reason: FillReason
    execution_style: ExecutionStyle
    requested_quantity: Quantity
    filled_quantity: Quantity
    remaining_quantity: Quantity
    execution_price: Price | None
    total_cost: Decimal
    queue_model: QueueModel

    def __post_init__(self) -> None:
        if (
            not isinstance(self.order_id, Identifier)
            or not isinstance(self.status, FillStatus)
            or not isinstance(self.reason, FillReason)
            or not isinstance(self.queue_model, QueueModel)
        ):
            raise FillSimulationError("Fill identity, status, reason and queue must be typed")
        if (
            any(
                not isinstance(value, Quantity)
                for value in (
                    self.requested_quantity,
                    self.filled_quantity,
                    self.remaining_quantity,
                )
            )
            or self.requested_quantity.units == 0
        ):
            raise FillSimulationError(
                "Fill quantities must be canonical and requested quantity positive"
            )
        if (
            self.filled_quantity.units + self.remaining_quantity.units
            != self.requested_quantity.units
        ):
            raise FillSimulationError("Fill result quantities must reconcile")
        if not isinstance(self.execution_style, ExecutionStyle):
            raise FillSimulationError("Fill result execution style must be typed")
        if self.status is FillStatus.MISSED and (
            self.filled_quantity.units != 0 or self.execution_price is not None
        ):
            raise FillSimulationError("Missed fill cannot report executed quantity or price")
        if self.status is not FillStatus.MISSED and (
            self.filled_quantity.units == 0 or self.execution_price is None
        ):
            raise FillSimulationError("Executed fill must report positive quantity and price")
        if (
            not isinstance(self.total_cost, Decimal)
            or not self.total_cost.is_finite()
            or self.total_cost < 0
        ):
            raise FillSimulationError("Fill cost must be finite and nonnegative")
        expected_status = (
            FillStatus.MISSED
            if self.filled_quantity.units == 0
            else FillStatus.COMPLETE
            if self.remaining_quantity.units == 0
            else FillStatus.PARTIAL
        )
        if self.status is not expected_status:
            raise FillSimulationError("Fill status must agree with reconciled quantities")
        if self.execution_price is not None and not isinstance(self.execution_price, Price):
            raise FillSimulationError("Execution price must be canonical")
        expected_cost = (
            self.execution_price.cost(self.filled_quantity) if self.execution_price else Decimal(0)
        )
        if self.total_cost != expected_cost:
            raise FillSimulationError("Fill cost must equal executed price times quantity")


def _whole_shares(volume: Decimal, requested: int) -> int:
    return min(requested, int(volume.to_integral_value(rounding=ROUND_FLOOR)))


@decimal_calculation
def simulate_fill(
    order: SimulatedOrder,
    quote: MarketDataQuote,
    *,
    queue_model: QueueModel,
    now: datetime,
    maximum_age_ms: int,
    resting_evidence: RestingTradeEvidence | None = None,
) -> FillResult:
    """Simulate one deterministic snapshot event with explicit queue assumptions.

    Fractional displayed/flow volume is preserved until the final whole-share
    executable quantity is determined; no fractional fill is silently rounded up.
    """
    if not isinstance(order, SimulatedOrder) or not isinstance(quote, MarketDataQuote):
        raise FillSimulationError("Expected typed simulated order and canonical quote")
    if not isinstance(queue_model, QueueModel):
        raise FillSimulationError("Queue model must be explicit")
    if order.market != quote.market or order.venue_market_id != quote.venue_market_id:
        raise FillSimulationError("Quote identity does not match simulated order")
    if quote.venue is not Venue.SUSQ:
        raise FillSimulationError("Fill simulator only models Susquehanna execution")
    if type(maximum_age_ms) is not int or maximum_age_ms <= 0:
        raise FillSimulationError("Fill simulation freshness bound must be positive milliseconds")
    try:
        fresh = order.created_at <= utc(now) and quote.is_fresh(utc(now), maximum_age_ms)
    except DomainError:
        fresh = False
    if not fresh:
        return _filled(order, queue_model, None, 0, FillReason.DATA_UNUSABLE)
    if order.style is ExecutionStyle.TAKER:
        return _marketable_fill(order, quote, queue_model)
    if not isinstance(resting_evidence, RestingTradeEvidence):
        raise FillSimulationError("Resting fill requires post-placement trade and queue evidence")
    if (
        resting_evidence.order_id != order.order_id
        or not order.created_at <= resting_evidence.observed_at <= utc(now)
    ):
        raise FillSimulationError(
            "Resting evidence must belong to this order after placement and before evaluation"
        )
    marketable = _marketable_price(order, quote)
    if marketable is not None:
        price, depth = marketable
        if price.ticks <= order.limit_price.ticks:
            return _filled(
                order,
                queue_model,
                price if _whole_shares(depth, order.quantity.units) else None,
                _whole_shares(depth, order.quantity.units),
                FillReason.MAKER_CROSSED_BOOK,
                execution_style=ExecutionStyle.TAKER,
            )
    queue = Decimal(0) if queue_model is QueueModel.OPTIMISTIC else resting_evidence.queue_ahead
    available = max(Decimal(0), resting_evidence.eligible_volume - queue)
    quantity = _whole_shares(available, order.quantity.units)
    return _filled(
        order,
        queue_model,
        order.limit_price if quantity else None,
        quantity,
        FillReason.RESTING_VOLUME if quantity else FillReason.QUEUE_UNFILLED,
    )


def _marketable_price(
    order: SimulatedOrder, quote: MarketDataQuote
) -> tuple[Price, Decimal] | None:
    if order.side is ContractSide.YES:
        if quote.best_ask is None:
            return None
        return quote.best_ask, quote.ask_size
    if quote.best_bid is None:
        return None
    return quote.best_bid.complement(), quote.bid_size


def _marketable_fill(
    order: SimulatedOrder, quote: MarketDataQuote, queue_model: QueueModel
) -> FillResult:
    executable = _marketable_price(order, quote)
    if executable is None:
        return _filled(order, queue_model, None, 0, FillReason.NO_EXECUTABLE_BOOK)
    price, depth = executable
    if price.ticks > order.limit_price.ticks:
        return _filled(order, queue_model, None, 0, FillReason.LIMIT_NOT_MARKETABLE)
    quantity = _whole_shares(depth, order.quantity.units)
    return _filled(
        order, queue_model, price if quantity else None, quantity, FillReason.MARKETABLE_DEPTH
    )


def _filled(
    order: SimulatedOrder,
    queue_model: QueueModel,
    execution_price: Price | None,
    filled: int,
    reason: FillReason,
    *,
    execution_style: ExecutionStyle | None = None,
) -> FillResult:
    quantity = Quantity(filled)
    status = (
        FillStatus.MISSED
        if filled == 0
        else FillStatus.COMPLETE
        if filled == order.quantity.units
        else FillStatus.PARTIAL
    )
    total_cost = execution_price.cost(quantity) if execution_price is not None else Decimal(0)
    return FillResult(
        order.order_id,
        status,
        reason,
        execution_style or order.style,
        order.quantity,
        quantity,
        Quantity(order.quantity.units - filled),
        execution_price,
        total_cost,
        queue_model,
    )
