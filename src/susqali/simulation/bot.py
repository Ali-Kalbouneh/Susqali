"""Deterministic end-to-end research simulation; never submits venue orders."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.values import Identifier, Venue
from susqali.execution.orders import (
    OrderEvent,
    OrderEventKind,
    OrderState,
    transition_order,
)
from susqali.execution.state_store import AccountSnapshot, PositionRecord
from susqali.finance.decision import (
    FinanceDisposition,
    FinancialDecision,
    FinancialDecisionRequest,
    evaluate_financial_decision,
)
from susqali.risk.portfolio import ContractSide
from susqali.simulation.fills import (
    FillResult,
    QueueModel,
    RestingTradeEvidence,
    SimulatedOrder,
    simulate_fill,
)


class BotSimulationError(ValueError):
    """The deterministic simulation cannot safely construct a complete run."""


@dataclass(frozen=True, slots=True)
class BotSimulationResult:
    decision: FinancialDecision
    fill: FillResult | None
    order_state: OrderState | None
    account: AccountSnapshot
    gross_scenario_pnl: tuple[tuple[Identifier, Decimal], ...]


@decimal_calculation
def simulate_bot_step(
    request: FinancialDecisionRequest,
    *,
    starting_balance: Decimal,
    queue_model: QueueModel = QueueModel.CONSERVATIVE,
    resting_evidence: RestingTradeEvidence | None = None,
) -> BotSimulationResult:
    """Run valuation/risk/timing, simulated fill, cash/position accounting, and P&L.

    This is a single step from a flat account. P&L is gross of fees and other
    execution allowances, not net realized profit.

    Output is research-only. Even a risk-approved intent is never converted to a
    network request or live-authorized order.
    """
    if not isinstance(request, FinancialDecisionRequest):
        raise BotSimulationError("Simulation requires a validated financial request")
    if (
        not isinstance(starting_balance, Decimal)
        or not starting_balance.is_finite()
        or starting_balance < 0
    ):
        raise BotSimulationError("Starting balance must be a finite nonnegative Decimal")
    if not isinstance(queue_model, QueueModel):
        raise BotSimulationError("Queue model must be explicit")
    if starting_balance != request.risk_snapshot.free_balance:
        raise BotSimulationError("Starting balance must match risk-approved free balance")

    if (
        request.portfolio_snapshot.positions
        or request.risk_snapshot.contract_exposures
        or request.has_conflicting_order
        or request.portfolio_snapshot.equity != starting_balance
    ):
        raise BotSimulationError("Single-step simulation requires a flat unencumbered account")

    decision = evaluate_financial_decision(request)
    if decision.disposition is not FinanceDisposition.PROPOSE or decision.intent is None:
        account = AccountSnapshot(request.evaluated_at, starting_balance, (), ())
        return BotSimulationResult(decision, None, None, account, ())

    intent = decision.intent
    portfolio_side = ContractSide(intent.side.value)
    susq_quotes = tuple(
        stream.quote
        for stream in request.state.streams
        if stream.synchronized
        and stream.market == request.market
        and stream.quote is not None
        and stream.quote.venue is Venue.SUSQ
    )
    if len(susq_quotes) != 1:
        raise BotSimulationError("Exactly one synchronized Susquehanna quote is required")
    quote = susq_quotes[0]
    assert quote is not None
    stable_id = hashlib.sha256(intent.timing_intent.intent_id.value.encode()).hexdigest()[:24]
    order_id = Identifier(f"sim-order-{stable_id}")
    order = SimulatedOrder(
        order_id,
        portfolio_side,
        intent.execution_style,
        intent.limit_price,
        intent.quantity,
        request.market,
        quote.venue_market_id,
        request.evaluated_at,
    )
    fill = simulate_fill(
        order,
        quote,
        queue_model=queue_model,
        now=request.evaluated_at,
        maximum_age_ms=request.edge_config.maximum_age_ms,
        resting_evidence=resting_evidence,
    )

    lifecycle = OrderState(order_id, intent.quantity)
    lifecycle = transition_order(lifecycle, OrderEvent(OrderEventKind.APPROVE_RISK))
    lifecycle = transition_order(lifecycle, OrderEvent(OrderEventKind.SUBMIT))
    venue_order_id = Identifier(f"sim-venue-{stable_id}")
    lifecycle = transition_order(
        lifecycle, OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=venue_order_id)
    )
    if fill.filled_quantity.units:
        fill_id = Identifier(f"sim-fill-{stable_id}")
        event_kind = (
            OrderEventKind.FILL
            if fill.filled_quantity == intent.quantity
            else OrderEventKind.PARTIAL_FILL
        )
        lifecycle = transition_order(
            lifecycle,
            OrderEvent(event_kind, fill.filled_quantity, fill_id=fill_id),
        )

    ending_balance = starting_balance - fill.total_cost
    positions: tuple[PositionRecord, ...] = ()
    gross_scenario_pnl: list[tuple[Identifier, Decimal]] = []
    if fill.filled_quantity.units:
        if ending_balance < 0 or fill.execution_price is None:
            raise BotSimulationError("Simulated fill exceeds available cash")
        positions = (
            PositionRecord(
                quote.venue_market_id,
                Identifier(request.market.stable_key().replace("|", ":")),
                portfolio_side,
                Decimal(fill.filled_quantity.units),
                fill.total_cost,
            ),
        )
        for outcome in request.joint_outcomes:
            yes = request.market in outcome.yes_markets
            wins = yes if portfolio_side is ContractSide.YES else not yes
            payout = Decimal(fill.filled_quantity.units if wins else 0)
            gross_scenario_pnl.append((outcome.scenario_id, payout - fill.total_cost))

    snapshot = AccountSnapshot(
        request.evaluated_at,
        ending_balance,
        positions,
        (lifecycle,),
    )
    return BotSimulationResult(decision, fill, lifecycle, snapshot, tuple(gross_scenario_pnl))
