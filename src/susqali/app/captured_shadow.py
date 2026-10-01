"""Versioned blocked research policy for captured inputs; no account authority."""

from dataclasses import replace
from decimal import Decimal

from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Quantity
from susqali.finance.decision import FinancialDecisionRequest
from susqali.operations.research_config import ResearchConfig
from susqali.risk.engine import RiskLimits, RiskSnapshot
from susqali.risk.portfolio import PortfolioLimits, PortfolioSnapshot
from susqali.simulation.recorded import RecordedEvent
from susqali.simulation.runner import BotReplayResult, run_bot_recording
from susqali.strategy.timing import DecisionHistory


def replay_captured(events: tuple[RecordedEvent, ...], config: ResearchConfig) -> BotReplayResult:
    """Replay through the existing engine with hypothetical cash and disabled mappings.

    This is a pipeline/recovery diagnostic, not a calibrated strategy or a real
    reconciled portfolio. Risk limits are zero and execution planning is disabled.
    """
    cash = config.simulated_starting_balance
    quantity = Quantity(1)
    allowance = config.costs.entry_cost(quantity) + config.costs.settlement_cost(quantity)
    templates = tuple(
        FinancialDecisionRequest(
            observation_id=Identifier("capture:policy"),
            strategy_id=Identifier("strategy:blocked-capture-v1"),
            market=market,
            state=CanonicalMarketState(),
            evaluated_at=events[0].at,
            mapping_approved=False,
            mapping_penalty=Decimal(1),
            requested_quantity=quantity,
            maximum_decision_uncertainty=Decimal(0),
            maximum_maker_disagreement=Decimal(0),
            execution_plan_ready=False,
            has_conflicting_order=False,
            reference_config=config.valuation.reference,
            uncertainty_config=config.valuation.uncertainty,
            edge_config=replace(config.valuation.edge, per_contract_cost=allowance),
            timing_policy=config.valuation.timing,
            decision_history=DecisionHistory(),
            risk_snapshot=RiskSnapshot(cash),
            risk_limits=RiskLimits(Decimal(0), Decimal(0), Decimal(0)),
            portfolio_snapshot=PortfolioSnapshot((), cash, cash, Decimal(0)),
            portfolio_memberships=(),
            portfolio_limits=PortfolioLimits(Decimal(0), Decimal(0), Decimal(0), Decimal(0)),
            joint_outcomes=(),
            outcome_space_verified=False,
        )
        for market in sorted({event.market for event in events}, key=lambda item: item.stable_key())
    )
    return run_bot_recording(
        events,
        templates,
        starting_balance=cash,
        costs=config.costs,
        queue_model=config.queue_model,
    )
