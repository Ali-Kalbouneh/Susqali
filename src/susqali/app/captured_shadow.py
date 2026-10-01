"""Versioned blocked research policy for captured inputs; no account authority."""

from decimal import Decimal

from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Quantity, Venue
from susqali.finance.decision import FinancialDecisionRequest
from susqali.operations.research_config import ResearchConfig
from susqali.risk.engine import RiskLimits, RiskSnapshot
from susqali.risk.portfolio import PortfolioLimits, PortfolioSnapshot
from susqali.simulation.recorded import RecordedEvent
from susqali.simulation.runner import BotReplayResult, run_bot_recording
from susqali.strategy.timing import DecisionHistory, TimingPolicy
from susqali.valuation.edge import EdgeConfig, UncertaintyConfig
from susqali.valuation.reference import ReferenceBlendConfig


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
            reference_config=ReferenceBlendConfig(
                5000,
                2500,
                Decimal("0.0001"),
                ((Venue.KALSHI, Decimal(1)), (Venue.POLYMARKET, Decimal(1))),
                50,
            ),
            uncertainty_config=UncertaintyConfig(
                5000, Decimal(1), Decimal(1), Decimal(1), Decimal(1), Decimal(1), 50
            ),
            edge_config=EdgeConfig(5000, allowance, Decimal(1), Decimal(1), 50),
            timing_policy=TimingPolicy(Decimal(1), 1, 0, 0),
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
