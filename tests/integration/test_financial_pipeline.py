import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Quantity, Venue
from susqali.finance.decision import FinancialDecisionRequest, evaluate_financial_decision
from susqali.risk.engine import RiskLimits, RiskSnapshot
from susqali.risk.portfolio import JointOutcome, PortfolioLimits, PortfolioSnapshot
from susqali.strategy.timing import DecisionHistory, TimingPolicy
from susqali.valuation.edge import EdgeConfig, UncertaintyConfig
from susqali.valuation.reference import ReferenceBlendConfig

NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)


def normalized_three_venue_snapshot(order: tuple[Venue, ...]) -> CanonicalMarketState:
    values = {
        Venue.KALSHI: (Decimal("0.70"), Decimal("0.01")),
        Venue.POLYMARKET: (Decimal("0.70"), Decimal("0.01")),
        Venue.SUSQ: (Decimal("0.45"), Decimal("0.05")),
    }
    state = CanonicalMarketState()
    for venue in order:
        midpoint, half_spread = values[venue]
        quote = MarketDataQuote(
            Identifier(f"{venue.value}:replay-event"),
            MARKET,
            venue,
            Identifier(f"{venue.value}:replay-market"),
            Price.from_string(format(midpoint - half_spread, ".6f")),
            Price.from_string(format(midpoint + half_spread, ".6f")),
            Decimal(100),
            Decimal(100),
            NOW,
            NOW,
            SourceStatus.HEALTHY,
            1,
        )
        state = state.accept_snapshot(quote)
    return state


def replay_request(state: CanonicalMarketState) -> FinancialDecisionRequest:
    return FinancialDecisionRequest(
        observation_id=Identifier("obs:finance-replay"),
        strategy_id=Identifier("strategy:reference-anchor"),
        market=MARKET,
        state=state,
        evaluated_at=NOW,
        mapping_approved=True,
        mapping_penalty=Decimal("0.01"),
        requested_quantity=Quantity(10),
        maximum_decision_uncertainty=Decimal("0.5"),
        maximum_maker_disagreement=Decimal("0.1"),
        execution_plan_ready=True,
        has_conflicting_order=False,
        reference_config=ReferenceBlendConfig(
            5_000,
            2_500,
            Decimal("0.0001"),
            ((Venue.KALSHI, Decimal(1)), (Venue.POLYMARKET, Decimal(1))),
            50,
        ),
        uncertainty_config=UncertaintyConfig(
            5_000, Decimal("0.01"), Decimal(1), Decimal(1), Decimal(1), Decimal("0.5"), 50
        ),
        edge_config=EdgeConfig(5_000, Decimal("0.01"), Decimal(0), Decimal("0.02"), 50),
        timing_policy=TimingPolicy(Decimal("0.02"), 1, 0, 0),
        decision_history=DecisionHistory(),
        risk_snapshot=RiskSnapshot(Decimal(100_000)),
        risk_limits=RiskLimits(Decimal(1_000), Decimal(1_000), Decimal(0)),
        portfolio_snapshot=PortfolioSnapshot((), Decimal(100_000), Decimal(100_000), Decimal(0)),
        portfolio_memberships=(),
        portfolio_limits=PortfolioLimits(
            Decimal(10_000), Decimal(10_000), Decimal(10_000), Decimal(10_000)
        ),
        joint_outcomes=(
            JointOutcome(Identifier("scenario:no"), frozenset()),
            JointOutcome(Identifier("scenario:yes"), frozenset({MARKET})),
        ),
        outcome_space_verified=True,
        account_as_of=NOW,
        account_reconciled=True,
    )


def test_three_venue_financial_pipeline_matches_saved_baseline(repo_root: Path) -> None:
    baseline = json.loads((repo_root / "tests/baselines/finance-v2.json").read_text())
    expected = baseline["expected"]
    first_state = normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
    result = evaluate_financial_decision(replay_request(first_state))
    replayed = evaluate_financial_decision(
        replay_request(
            normalized_three_venue_snapshot((Venue.SUSQ, Venue.POLYMARKET, Venue.KALSHI))
        )
    )
    assert result == replayed
    assert result.reference is not None and result.uncertainty is not None
    assert result.risk_decision is not None and result.portfolio_decision is not None
    assert result.intent is not None
    assert result.disposition.value == expected["disposition"]
    assert result.reason.value == expected["reason"]
    assert str(result.reference.fair_probability) == expected["reference_probability"]
    assert str(result.uncertainty.value) == expected["uncertainty"]
    assert result.intent.side.value == expected["side"]
    assert str(result.intent.limit_price.decimal()) == expected["limit_price"]
    assert result.intent.quantity.units == expected["quantity"]
    assert str(result.intent.net_edge) == expected["net_edge_per_share"]
    assert result.risk_decision.action.value == expected["risk_action"]
    assert str(result.risk_decision.order_worst_case_loss) == expected["order_worst_case_loss"]
    assert [str(item.loss) for item in result.portfolio_decision.scenario_losses] == expected[
        "scenario_losses"
    ]
    assert str(result.portfolio_decision.worst_case_loss) == expected["portfolio_worst_case_loss"]
    assert result.intent.timing_intent.submission_authorized is expected["submission_authorized"]


def test_financial_replay_is_identical_after_process_restart(repo_root: Path) -> None:
    source = str(repo_root / "tests/integration/test_financial_pipeline.py")
    replay_script = f"""
import json, runpy
ns = runpy.run_path({source!r})
state = ns['normalized_three_venue_snapshot']((
    ns['Venue'].KALSHI, ns['Venue'].POLYMARKET, ns['Venue'].SUSQ
))
request = ns['replay_request'](state)
result = ns['evaluate_financial_decision'](request)
print(json.dumps({{
    'disposition': result.disposition.value,
    'reason': result.reason.value,
    'edge': str(result.intent.net_edge) if result.intent else None,
    'risk': result.risk_decision.action.value if result.risk_decision else None,
    'portfolio_loss': (
        str(result.portfolio_decision.worst_case_loss)
        if result.portfolio_decision else None
    ),
    'intent_id': result.intent.timing_intent.intent_id.value if result.intent else None,
}}, sort_keys=True))
"""
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONHASHSEED"}
    outputs = [
        subprocess.run(
            [sys.executable, "-c", replay_script],
            cwd=repo_root,
            env={**environment, "PYTHONHASHSEED": seed},
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        for seed in ("3", "97")
    ]
    assert outputs[0] == outputs[1]
