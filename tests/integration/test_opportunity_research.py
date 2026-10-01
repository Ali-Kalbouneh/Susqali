from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Venue
from susqali.research.hypotheses import (
    HypothesisError,
    HypothesisRegistry,
    HypothesisStatus,
    OpportunityHypothesis,
    PromotionEvidence,
)
from susqali.research.opportunities import OpportunityCandidate, detect_complete_set

NOW = datetime(2026, 9, 30, 20, tzinfo=UTC)
FIRST = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
SECOND = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "03", Party.DEMOCRATIC)


def _quote(market: MarketKey, ask: str, event_id: str) -> MarketDataQuote:
    return MarketDataQuote(
        event_id=Identifier(event_id),
        market=market,
        venue=Venue.SUSQ,
        venue_market_id=Identifier(f"susq:{market.district}:yes"),
        best_bid=Price.from_string("0.20"),
        best_ask=Price.from_string(ask),
        bid_size=Decimal(10),
        ask_size=Decimal(10),
        event_timestamp=NOW,
        received_timestamp=NOW,
        status=SourceStatus.HEALTHY,
    )


def _research_pipeline() -> tuple[OpportunityCandidate, HypothesisRegistry]:
    candidate = detect_complete_set(
        (_quote(FIRST, "0.35", "synthetic:alpha:1"), _quote(SECOND, "0.50", "synthetic:alpha:2")),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        outcomes_verified=True,
        atomic_or_bounded_legging=False,
    )
    assert candidate is not None
    hypothesis = OpportunityHypothesis(
        hypothesis_id=candidate.opportunity_id,
        version="alpha-replay-v1",
        strategy_family="structural",
        observation="Synthetic complete-set ask total is below payout before unmatched-leg risk",
        economic_mechanism="A verified outcome basket may be underpriced",
        falsification_test=(
            "Reject if any scenario, cost, or partial-fill assumption removes net value"
        ),
        required_data=("synthetic order books", "verified payoff relation"),
        expected_edge_per_unit=candidate.expected_edge,
        estimated_fill_probability=Decimal("0.5"),
        estimated_capacity=candidate.estimated_capacity,
        confidence=Decimal("0.5"),
        execution_risk_penalty=Decimal("0.02"),
        complexity_penalty=Decimal("0.01"),
        correlation_penalty=Decimal("0.01"),
        sample_count=0,
        minimum_sample_count=100,
        tests_attempted=4,
        lookahead_reviewed=False,
        multiple_testing_adjusted=False,
        created_at=NOW,
    )
    return candidate, HypothesisRegistry().register(hypothesis)


def test_synthetic_opportunity_to_research_registry_is_deterministic_and_fail_closed() -> None:
    candidate_a, registry_a = _research_pipeline()
    candidate_b, registry_b = _research_pipeline()
    assert candidate_a == candidate_b
    assert registry_a == registry_b
    assert candidate_a.expected_edge == Decimal("0.13")
    assert candidate_a.payoff_by_scenario == (
        ("outcome_0_wins", Decimal("0.13")),
        ("outcome_1_wins", Decimal("0.13")),
        ("only_leg_0_fills_then_other_wins", Decimal("-0.36")),
        ("only_leg_1_fills_then_other_wins", Decimal("-0.51")),
    )
    hypothesis = registry_a.ranked_research()[0]
    assert hypothesis.status is HypothesisStatus.RESEARCH
    assert hypothesis.research_score == Decimal("0.035")
    assert len(hypothesis.warnings) == 3
    with pytest.raises(HypothesisError, match="sample count"):
        registry_a.transition(
            hypothesis.hypothesis_id,
            hypothesis.version,
            HypothesisStatus.SHADOW,
            evidence=PromotionEvidence(
                out_of_sample_complete=True,
                leakage_reviewed=True,
                sample_count=0,
            ),
        )
    assert registry_a.entries[0].status is HypothesisStatus.RESEARCH
