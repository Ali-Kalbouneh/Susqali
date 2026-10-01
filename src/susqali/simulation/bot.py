"""Deterministic end-to-end research simulation; never submits venue orders."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.values import Identifier, Quantity, Venue
from susqali.execution.orders import (
    OrderEvent,
    OrderEventKind,
    OrderState,
    OrderStatus,
    transition_order,
)
from susqali.execution.state_store import AccountSnapshot, PositionRecord
from susqali.finance.decision import (
    FinanceDisposition,
    FinancialDecision,
    FinancialDecisionRequest,
    evaluate_financial_decision,
)
from susqali.risk.engine import _amount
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
    net_scenario_pnl: tuple[tuple[Identifier, Decimal], ...]


@dataclass(frozen=True, slots=True)
class ExecutionCostModel:
    fee_per_order: Decimal
    fee_per_share: Decimal
    settlement_fee_per_share: Decimal

    def __post_init__(self) -> None:
        if any(
            not _amount(value)
            for value in (self.fee_per_order, self.fee_per_share, self.settlement_fee_per_share)
        ):
            raise BotSimulationError("Execution fees must be finite nonnegative Decimals")

    @decimal_calculation
    def entry_cost(self, filled: Quantity) -> Decimal:
        if not isinstance(filled, Quantity):
            raise BotSimulationError("Fee calculation requires a validated quantity")
        if filled.units == 0:
            return Decimal(0)
        return self.fee_per_order + self.fee_per_share * Decimal(filled.units)

    @decimal_calculation
    def settlement_cost(self, filled: Quantity) -> Decimal:
        if not isinstance(filled, Quantity):
            raise BotSimulationError("Fee calculation requires a validated quantity")
        return self.settlement_fee_per_share * Decimal(filled.units)


@decimal_calculation
def simulate_bot_step(
    request: FinancialDecisionRequest,
    *,
    starting_balance: Decimal,
    queue_model: QueueModel = QueueModel.CONSERVATIVE,
    resting_evidence: RestingTradeEvidence | None = None,
    costs: ExecutionCostModel | None = None,
) -> BotSimulationResult:
    """Run one flat-account decision, simulated fill, cash accounting, and scenario P&L.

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
    if costs is None:
        costs = ExecutionCostModel(Decimal(0), Decimal(0), Decimal(0))
    if not isinstance(costs, ExecutionCostModel):
        raise BotSimulationError("Execution cost model must be explicit")
    if costs.entry_cost(request.requested_quantity) + costs.settlement_cost(
        request.requested_quantity
    ) > request.edge_config.per_contract_cost * Decimal(request.requested_quantity.units):
        raise BotSimulationError("Simulated fees exceed the decision's reserved cost allowance")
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
        return BotSimulationResult(decision, None, None, account, (), ())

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
    entry_cost = costs.entry_cost(fill.filled_quantity)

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
    if lifecycle.status is not OrderStatus.FILLED:
        lifecycle = transition_order(lifecycle, OrderEvent(OrderEventKind.REQUEST_CANCEL))
        lifecycle = transition_order(lifecycle, OrderEvent(OrderEventKind.CONFIRM_CANCEL))

    ending_balance = starting_balance - fill.total_cost - entry_cost
    positions: tuple[PositionRecord, ...] = ()
    gross_scenario_pnl: list[tuple[Identifier, Decimal]] = []
    net_scenario_pnl: list[tuple[Identifier, Decimal]] = []
    if fill.filled_quantity.units:
        if ending_balance < 0 or fill.execution_price is None:
            raise BotSimulationError("Simulated fill exceeds available cash")
        positions = (
            PositionRecord(
                quote.venue_market_id,
                Identifier(request.market.stable_key().replace("|", ":")),
                portfolio_side,
                Decimal(fill.filled_quantity.units),
                fill.total_cost + entry_cost,
            ),
        )
        for outcome in request.joint_outcomes:
            yes = request.market in outcome.yes_markets
            wins = yes if portfolio_side is ContractSide.YES else not yes
            payout = Decimal(fill.filled_quantity.units if wins else 0)
            gross_scenario_pnl.append((outcome.scenario_id, payout - fill.total_cost))
            net_scenario_pnl.append(
                (
                    outcome.scenario_id,
                    payout
                    - fill.total_cost
                    - entry_cost
                    - costs.settlement_cost(fill.filled_quantity),
                )
            )

    snapshot = AccountSnapshot(
        request.evaluated_at,
        ending_balance,
        positions,
        (lifecycle,),
    )
    return BotSimulationResult(
        decision,
        fill,
        lifecycle,
        snapshot,
        tuple(gross_scenario_pnl),
        tuple(net_scenario_pnl),
    )
