from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Venue
from susqali.research.opportunities import (
    ContractSide,
    OpportunityCandidate,
    OpportunityError,
    OpportunityLeg,
    OpportunityType,
    detect_complete_set,
    detect_internal_complement,
    detect_logical_bound,
    detect_market_making,
    detect_relative_value,
    detect_stale_quote,
)

NOW = datetime(2026, 9, 30, 20, tzinfo=UTC)
MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
OTHER = replace(MARKET, district="03")


def quote(
    venue: Venue,
    market: MarketKey = MARKET,
    *,
    bid: str = "0.30",
    ask: str = "0.40",
    age_ms: int = 0,
    size: Decimal = Decimal(10),
    status: SourceStatus = SourceStatus.HEALTHY,
    event: str | None = None,
    market_ref: str = "",
) -> MarketDataQuote:
    observed = NOW - timedelta(milliseconds=age_ms)
    return MarketDataQuote(
        Identifier(event or f"{venue.value}:{market.district or 'race'}:{age_ms}"),
        market,
        venue,
        Identifier(f"{venue.value}:market:{market.district or 'race'}{market_ref}"),
        Price.from_string(bid),
        Price.from_string(ask),
        size,
        size,
        observed,
        observed,
        status,
    )


def test_internal_complement_requires_verified_relationship_and_positive_net_payoff() -> None:
    opportunity = detect_internal_complement(
        quote(Venue.SUSQ, bid="0.30", ask="0.60"),
        quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no"),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        complement_verified=True,
        atomic_or_bounded_legging=True,
    )
    assert opportunity is not None
    assert opportunity.opportunity_type is OpportunityType.COMPLEMENT
    assert opportunity.expected_edge == Decimal("0.08")
    assert opportunity.payoff_guaranteed_across_modeled_scenarios
    assert {leg.side for leg in opportunity.required_legs} == {ContractSide.YES, ContractSide.NO}
    unbounded = detect_internal_complement(
        quote(Venue.SUSQ, bid="0.30", ask="0.60"),
        quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no"),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        complement_verified=True,
        atomic_or_bounded_legging=False,
    )
    assert unbounded is not None
    assert not unbounded.payoff_guaranteed_across_modeled_scenarios
    assert any(value < 0 for _, value in unbounded.payoff_by_scenario)
    assert (
        detect_internal_complement(
            quote(Venue.SUSQ, bid="0.30", ask="0.60"),
            quote(Venue.SUSQ, bid="0.20", ask="0.70", market_ref=":no"),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal("0.01"),
            complement_verified=True,
            atomic_or_bounded_legging=True,
        )
        is None
    )
    assert (
        detect_internal_complement(
            quote(Venue.SUSQ),
            quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no"),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(0),
            complement_verified=False,
            atomic_or_bounded_legging=True,
        )
        is None
    )


def test_internal_complement_fails_closed_on_stale_or_incomplete_book() -> None:
    stale = quote(Venue.SUSQ, age_ms=5_001)
    assert (
        detect_internal_complement(
            stale,
            quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no"),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(0),
            complement_verified=True,
            atomic_or_bounded_legging=True,
        )
        is None
    )
    missing_ask = replace(
        quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no"),
        best_ask=None,
        ask_size=Decimal(0),
    )
    assert (
        detect_internal_complement(
            stale,
            missing_ask,
            now=NOW,
            maximum_age_ms=10_000,
            per_share_cost=Decimal(0),
            complement_verified=True,
            atomic_or_bounded_legging=True,
        )
        is None
    )


def test_complete_set_payoff_requires_verified_outcome_space_and_models_legging() -> None:
    quotes = (quote(Venue.SUSQ, MARKET, ask="0.35"), quote(Venue.SUSQ, OTHER, ask="0.50"))
    unverified = detect_complete_set(
        quotes,
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        outcomes_verified=False,
        atomic_or_bounded_legging=True,
    )
    assert unverified is None
    candidate = detect_complete_set(
        quotes,
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        outcomes_verified=True,
        atomic_or_bounded_legging=False,
    )
    assert candidate is not None
    assert candidate.expected_edge == Decimal("0.13")
    assert not candidate.payoff_guaranteed_across_modeled_scenarios
    assert "Partial fills" in candidate.execution_assumptions[-1]
    assert len(candidate.payoff_by_scenario) == 4
    assert any(
        value < 0 for name, value in candidate.payoff_by_scenario if name.startswith("only_leg")
    )
    atomic_candidate = detect_complete_set(
        quotes,
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        outcomes_verified=True,
        atomic_or_bounded_legging=True,
    )
    assert atomic_candidate is not None
    assert atomic_candidate.payoff_guaranteed_across_modeled_scenarios
    assert len(atomic_candidate.payoff_by_scenario) == 2
    assert (
        detect_complete_set(
            (quotes[0], replace(quotes[1], market=MARKET)),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(0),
            outcomes_verified=True,
            atomic_or_bounded_legging=True,
        )
        is None
    )


def test_complete_set_costs_and_depth_can_remove_apparent_opportunity() -> None:
    quotes = (
        quote(Venue.SUSQ, MARKET, ask="0.48", size=Decimal(3)),
        quote(Venue.SUSQ, OTHER, ask="0.50", size=Decimal(2)),
    )
    result = detect_complete_set(
        quotes,
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.02"),
        outcomes_verified=True,
        atomic_or_bounded_legging=True,
    )
    assert result is None


def test_verified_logical_bound_yields_coverage_of_every_valid_joint_state() -> None:
    subset = quote(Venue.SUSQ, MARKET, bid="0.40", ask="0.45")
    superset = quote(Venue.SUSQ, OTHER, bid="0.10", ask="0.30")
    candidate = detect_logical_bound(
        subset,
        superset,
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        subset_relation_verified=True,
        legging_bounded=True,
    )
    assert candidate is not None
    assert candidate.expected_edge == Decimal("0.08")
    assert candidate.payoff_guaranteed_across_modeled_scenarios
    assert {leg.side for leg in candidate.required_legs} == {ContractSide.NO, ContractSide.YES}
    assert {name for name, _ in candidate.payoff_by_scenario} == {
        "subset_true",
        "superset_only_true",
        "both_false",
    }
    assert (
        detect_logical_bound(
            subset,
            superset,
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(0),
            subset_relation_verified=False,
            legging_bounded=True,
        )
        is None
    )


def test_logical_bound_without_bounded_legging_is_not_claimed_as_guaranteed() -> None:
    candidate = detect_logical_bound(
        quote(Venue.SUSQ, MARKET, bid="0.40"),
        quote(Venue.SUSQ, OTHER, ask="0.30"),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal(0),
        subset_relation_verified=True,
        legging_bounded=False,
    )
    assert candidate is not None
    assert not candidate.payoff_guaranteed_across_modeled_scenarios
    assert any(
        name.startswith("only_") and value < 0 for name, value in candidate.payoff_by_scenario
    )


def test_stale_quote_detector_needs_edge_freshness_and_verified_basis() -> None:
    target = quote(Venue.SUSQ, bid="0.30", ask="0.40", age_ms=2_000)
    candidate = detect_stale_quote(
        target,
        reference_probability=Decimal("0.55"),
        now=NOW,
        stale_after_ms=1_000,
        maximum_reference_age_ms=5_000,
        reference_age_ms=100,
        reference_snapshot_id=Identifier("reference:1"),
        per_share_cost=Decimal("0.01"),
        relationship_verified=True,
    )
    assert candidate is not None
    assert candidate.expected_edge == Decimal("0.14")
    assert candidate.opportunity_type is OpportunityType.STALE_QUOTE
    assert (
        detect_stale_quote(
            target,
            reference_probability=Decimal("0.55"),
            now=NOW,
            stale_after_ms=3_000,
            maximum_reference_age_ms=5_000,
            reference_age_ms=100,
            reference_snapshot_id=Identifier("reference:2"),
            per_share_cost=Decimal(0),
            relationship_verified=True,
        )
        is None
    )
    assert (
        detect_stale_quote(
            target,
            reference_probability=Decimal("0.55"),
            now=NOW,
            stale_after_ms=1_000,
            maximum_reference_age_ms=5_000,
            reference_age_ms=100,
            reference_snapshot_id=Identifier("reference:3"),
            per_share_cost=Decimal(0),
            relationship_verified=False,
        )
        is None
    )


def test_market_making_accounts_for_cost_adverse_selection_and_inventory() -> None:
    candidate = detect_market_making(
        quote(Venue.SUSQ, bid="0.30", ask="0.40"),
        fair_probability=Decimal("0.50"),
        proposed_bid=Decimal("0.42"),
        proposed_ask=Decimal("0.60"),
        proposed_capacity=Decimal(4),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        adverse_selection_allowance=Decimal("0.02"),
        inventory_penalty=Decimal("0.01"),
    )
    assert candidate is not None
    assert candidate.opportunity_type is OpportunityType.MARKET_MAKING
    assert candidate.required_legs[0].side is ContractSide.NO
    assert candidate.expected_edge == Decimal("0.06")
    assert candidate.estimated_capacity == Decimal(4)
    assert "Queue position" in candidate.execution_assumptions[-1]


def test_relative_value_requires_same_canonical_payoff_and_uses_external_midpoint() -> None:
    target = quote(Venue.SUSQ, ask="0.40")
    reference = quote(Venue.KALSHI, bid="0.50", ask="0.60")
    result = detect_relative_value(
        target,
        reference,
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        payoff_equivalence_verified=True,
    )
    assert result is not None
    assert result.expected_edge == Decimal("0.14")
    assert not result.payoff_guaranteed_across_modeled_scenarios
    assert "not an executable hedge" in result.execution_assumptions[-1]
    mismatched = replace(reference, market=OTHER)
    assert (
        detect_relative_value(
            target,
            mismatched,
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(0),
            payoff_equivalence_verified=True,
        )
        is None
    )


@pytest.mark.parametrize(
    "mutation",
    [
        {"expected_edge": Decimal("NaN")},
        {"status": "canary"},
        {"confidence": Decimal("1.1")},
        {
            "payoff_guaranteed_across_modeled_scenarios": True,
            "payoff_by_scenario": (("loss", Decimal(-1)),),
        },
    ],
)
def test_candidate_contract_rejects_invalid_or_promoted_records(
    mutation: dict[str, object],
) -> None:
    quote_candidate = detect_internal_complement(
        quote(Venue.SUSQ, bid="0.30", ask="0.60"),
        quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no"),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal("0.01"),
        complement_verified=True,
        atomic_or_bounded_legging=True,
    )
    assert quote_candidate is not None
    with pytest.raises(OpportunityError):
        replace(quote_candidate, **cast(Any, mutation))


def test_detectors_reject_float_inputs_instead_of_using_binary_financial_arithmetic() -> None:
    with pytest.raises(OpportunityError, match="finite nonnegative Decimal"):
        detect_internal_complement(
            quote(Venue.SUSQ),
            quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no"),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=0.01,  # type: ignore[arg-type]
            complement_verified=True,
            atomic_or_bounded_legging=True,
        )


def test_internal_complement_rejects_identity_health_depth_and_boolean_failures() -> None:
    yes = quote(Venue.SUSQ, bid="0.20", ask="0.30")
    no = quote(Venue.SUSQ, bid="0.20", ask="0.30", market_ref=":no")
    common: Any = {
        "now": NOW,
        "maximum_age_ms": 5_000,
        "per_share_cost": Decimal(0),
        "complement_verified": True,
        "atomic_or_bounded_legging": True,
    }
    assert detect_internal_complement(replace(yes, market=OTHER), no, **common) is None
    assert (
        detect_internal_complement(yes, replace(no, venue_market_id=yes.venue_market_id), **common)
        is None
    )
    assert (
        detect_internal_complement(yes, replace(no, status=SourceStatus.DEGRADED), **common) is None
    )
    assert detect_internal_complement(replace(yes, ask_size=Decimal(0)), no, **common) is None
    with pytest.raises(OpportunityError, match="explicit booleans"):
        detect_internal_complement(yes, no, **(common | {"complement_verified": 1}))


def test_complete_set_rejects_invalid_venues_health_books_and_nonpositive_profit() -> None:
    first, second = quote(Venue.SUSQ), quote(Venue.SUSQ, OTHER)
    common: Any = {
        "now": NOW,
        "maximum_age_ms": 5_000,
        "per_share_cost": Decimal(0),
        "outcomes_verified": True,
        "atomic_or_bounded_legging": True,
    }
    assert detect_complete_set((), **common) is None
    assert detect_complete_set((first,), **common) is None
    assert detect_complete_set((first, quote(Venue.KALSHI, OTHER)), **common) is None
    assert detect_complete_set((first, replace(second, status=SourceStatus.DOWN)), **common) is None
    assert (
        detect_complete_set((first, replace(second, best_ask=None, ask_size=Decimal(0))), **common)
        is None
    )
    assert (
        detect_complete_set(
            (quote(Venue.SUSQ, ask="0.50"), quote(Venue.SUSQ, OTHER, ask="0.50")), **common
        )
        is None
    )
    with pytest.raises(OpportunityError, match="booleans"):
        detect_complete_set((first, second), **(common | {"outcomes_verified": 1}))


def test_logical_bound_rejects_nonmatching_inputs_and_nonpositive_profit() -> None:
    subset = quote(Venue.SUSQ, bid="0.40")
    superset = quote(Venue.SUSQ, OTHER, ask="0.30")
    common: Any = {
        "now": NOW,
        "maximum_age_ms": 5_000,
        "per_share_cost": Decimal(0),
        "subset_relation_verified": True,
        "legging_bounded": True,
    }
    assert detect_logical_bound(subset, subset, **common) is None
    assert detect_logical_bound(subset, quote(Venue.KALSHI, OTHER, ask="0.30"), **common) is None
    assert (
        detect_logical_bound(
            subset, replace(superset, best_ask=None, ask_size=Decimal(0)), **common
        )
        is None
    )
    assert (
        detect_logical_bound(
            quote(Venue.SUSQ, bid="0.10"), quote(Venue.SUSQ, OTHER, ask="0.90"), **common
        )
        is None
    )
    with pytest.raises(OpportunityError, match="explicit"):
        detect_logical_bound(subset, superset, **(common | {"legging_bounded": 1}))


def test_stale_quote_rejects_stale_reference_unhealthy_target_bad_clock_and_empty_depth() -> None:
    target = quote(Venue.SUSQ, age_ms=2_000)
    common: Any = {
        "reference_probability": Decimal("0.60"),
        "now": NOW,
        "stale_after_ms": 1_000,
        "maximum_reference_age_ms": 5_000,
        "reference_age_ms": 100,
        "reference_snapshot_id": Identifier("reference:stale-test"),
        "per_share_cost": Decimal(0),
        "relationship_verified": True,
    }
    assert detect_stale_quote(replace(target, status=SourceStatus.DEGRADED), **common) is None
    assert detect_stale_quote(replace(target, ask_size=Decimal(0)), **common) is None
    with pytest.raises(OpportunityError, match="freshness bound"):
        detect_stale_quote(target, **(common | {"reference_age_ms": 5_001}))
    with pytest.raises(OpportunityError, match="snapshot identifier"):
        detect_stale_quote(target, **(common | {"reference_snapshot_id": "bad"}))
    assert detect_stale_quote(target, **(common | {"now": datetime(2026, 9, 30)})) is None
    with pytest.raises(OpportunityError, match="Maximum reference age"):
        detect_stale_quote(target, **(common | {"maximum_reference_age_ms": 0}))
    with pytest.raises(OpportunityError, match="probability"):
        detect_stale_quote(target, **(common | {"reference_probability": 1.1}))


def test_market_making_rejects_zero_edge_bad_book_and_invalid_configuration() -> None:
    target = quote(Venue.SUSQ)
    common: Any = {
        "fair_probability": Decimal("0.50"),
        "proposed_bid": Decimal("0.40"),
        "proposed_ask": Decimal("0.60"),
        "proposed_capacity": Decimal(3),
        "now": NOW,
        "maximum_age_ms": 5_000,
        "per_share_cost": Decimal(0),
        "adverse_selection_allowance": Decimal(0),
        "inventory_penalty": Decimal("0.10"),
    }
    assert detect_market_making(target, **common) is None
    assert detect_market_making(replace(target, venue=Venue.KALSHI), **common) is None
    assert (
        detect_market_making(
            replace(target, bid_size=Decimal(0), ask_size=Decimal(0)),
            **(common | {"inventory_penalty": Decimal(0)}),
        )
        is not None
    )
    with pytest.raises(OpportunityError, match="positive Decimal"):
        detect_market_making(target, **(common | {"proposed_capacity": Decimal(0)}))
    with pytest.raises(OpportunityError, match="below ask"):
        detect_market_making(target, **(common | {"proposed_ask": Decimal("0.40")}))
    with pytest.raises(OpportunityError, match="inventory penalty"):
        detect_market_making(target, **(common | {"inventory_penalty": Decimal(-1)}))
    with pytest.raises(OpportunityError, match=r"\[0, 1\]"):
        detect_market_making(target, **(common | {"fair_probability": Decimal("NaN")}))


def test_relative_value_rejects_unverified_venues_books_and_unprofitable_prices() -> None:
    target = quote(Venue.SUSQ, ask="0.40")
    reference = quote(Venue.KALSHI, bid="0.30", ask="0.50")
    common: Any = {
        "now": NOW,
        "maximum_age_ms": 5_000,
        "per_share_cost": Decimal(0),
        "payoff_equivalence_verified": True,
    }
    assert (
        detect_relative_value(
            target, replace(reference, best_bid=None, bid_size=Decimal(0)), **common
        )
        is None
    )
    assert (
        detect_relative_value(
            target, replace(reference, best_ask=None, ask_size=Decimal(0)), **common
        )
        is None
    )
    assert (
        detect_relative_value(target, replace(reference, best_bid=reference.best_ask), **common)
        is None
    )
    assert detect_relative_value(target, quote(Venue.SUSQ), **common) is None
    assert (
        detect_relative_value(replace(target, status=SourceStatus.STALE), reference, **common)
        is None
    )
    assert detect_relative_value(replace(target, ask_size=Decimal(0)), reference, **common) is None
    assert (
        detect_relative_value(target, quote(Venue.KALSHI, bid="0.20", ask="0.30"), **common) is None
    )
    with pytest.raises(OpportunityError, match="Payoff equivalence"):
        detect_relative_value(target, reference, **(common | {"payoff_equivalence_verified": 1}))


@pytest.mark.parametrize(
    "mutation",
    [
        {"market": "bad"},
        {"venue": "susq"},
        {"venue_market_id": "bad"},
        {"side": "yes"},
        {"price": 0.5},
        {"price": Decimal("1.1")},
        {"capacity": Decimal(0)},
    ],
)
def test_opportunity_leg_rejects_invalid_contract_fields(mutation: dict[str, object]) -> None:
    leg = OpportunityLeg(
        MARKET, Venue.SUSQ, Identifier("susq:market"), ContractSide.YES, Decimal("0.4"), Decimal(1)
    )
    with pytest.raises(OpportunityError):
        replace(leg, **cast(Any, mutation))


@pytest.mark.parametrize(
    "mutation",
    [
        {"opportunity_id": "bad"},
        {"detector_name": ""},
        {"detector_version": ""},
        {"opportunity_type": "unknown"},
        {"required_legs": ()},
        {"expected_edge": 0.1},
        {"payoff_by_scenario": ()},
        {"payoff_by_scenario": (("bad", Decimal("NaN")),)},
        {"payoff_by_scenario": (("same", Decimal(1)), ("same", Decimal(2)))},
        {"confidence": Decimal(-1)},
        {"estimated_fill_probability": Decimal("NaN")},
        {"estimated_capacity": Decimal(-1)},
        {"holding_horizon_seconds": True},
        {"invalidation_condition": ""},
        {"execution_assumptions": ()},
        {"evidence_snapshot_ids": ()},
        {"evidence_snapshot_ids": ("bad",)},
        {"payoff_guaranteed_across_modeled_scenarios": 1},
        {"created_at": datetime(2026, 9, 30)},
    ],
)
def test_candidate_contract_rejects_invalid_fields(mutation: dict[str, object]) -> None:
    candidate = detect_relative_value(
        quote(Venue.SUSQ, ask="0.40"),
        quote(Venue.KALSHI, bid="0.50", ask="0.60"),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal(0),
        payoff_equivalence_verified=True,
    )
    assert candidate is not None
    with pytest.raises(OpportunityError):
        replace(candidate, **cast(Any, mutation))


def test_candidate_contract_rejects_empty_identity_and_nonprofitable_guarantees() -> None:
    candidate = detect_relative_value(
        quote(Venue.SUSQ, ask="0.40"),
        quote(Venue.KALSHI, bid="0.50", ask="0.60"),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal(0),
        payoff_equivalence_verified=True,
    )
    assert candidate is not None
    for changes in (
        {"opportunity_id": "bad"},
        {"payoff_guaranteed_across_modeled_scenarios": True},
        {
            "payoff_guaranteed_across_modeled_scenarios": True,
            "payoff_by_scenario": (("loss", Decimal(0)),),
        },
    ):
        with pytest.raises((OpportunityError, ValueError)):
            replace(candidate, **cast(Any, changes))


def test_candidate_contract_requires_canonical_legs_and_verified_research_only_status() -> None:
    candidate = detect_relative_value(
        quote(Venue.SUSQ, ask="0.40"),
        quote(Venue.KALSHI, bid="0.50", ask="0.60"),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal(0),
        payoff_equivalence_verified=True,
    )
    assert candidate is not None
    with pytest.raises(OpportunityError, match="validated execution legs"):
        replace(candidate, required_legs=("bad",))  # type: ignore[arg-type]
    with pytest.raises(OpportunityError, match="research candidates only"):
        replace(candidate, status="shadow")
    with pytest.raises(OpportunityError, match="capacity"):
        replace(candidate, estimated_capacity=Decimal(-1))
    with pytest.raises(OpportunityError, match="horizon"):
        replace(candidate, holding_horizon_seconds=-1)


def test_detector_configuration_rejections_and_remaining_fail_closed_branches() -> None:
    first, second = quote(Venue.SUSQ), quote(Venue.SUSQ, OTHER)
    with pytest.raises(OpportunityError, match="finite nonnegative Decimal"):
        detect_complete_set(
            (first, second),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(-1),
            outcomes_verified=True,
            atomic_or_bounded_legging=True,
        )
    with pytest.raises(OpportunityError, match="finite nonnegative Decimal"):
        detect_logical_bound(
            first,
            second,
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(-1),
            subset_relation_verified=True,
            legging_bounded=True,
        )
    assert not detect_relative_value(
        replace(first, venue=Venue.KALSHI),
        quote(Venue.KALSHI),
        now=NOW,
        maximum_age_ms=5_000,
        per_share_cost=Decimal(0),
        payoff_equivalence_verified=True,
    )
    with pytest.raises(OpportunityError, match="finite nonnegative Decimal"):
        detect_relative_value(
            first,
            quote(Venue.KALSHI),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(-1),
            payoff_equivalence_verified=True,
        )
    assert (
        detect_stale_quote(
            replace(first, best_ask=None, ask_size=Decimal(0)),
            reference_probability=Decimal("0.6"),
            now=NOW,
            stale_after_ms=1,
            maximum_reference_age_ms=5_000,
            reference_age_ms=0,
            reference_snapshot_id=Identifier("ref:no-ask"),
            per_share_cost=Decimal(0),
            relationship_verified=True,
        )
        is None
    )
    with pytest.raises(OpportunityError, match="explicitly verified"):
        detect_stale_quote(
            first,
            reference_probability=Decimal("0.6"),
            now=NOW,
            stale_after_ms=1,
            maximum_reference_age_ms=5_000,
            reference_age_ms=0,
            reference_snapshot_id=Identifier("ref:bad-basis"),
            per_share_cost=Decimal(0),
            relationship_verified=1,  # type: ignore[arg-type]
        )
    with pytest.raises(OpportunityError, match="finite nonnegative Decimal"):
        detect_stale_quote(
            first,
            reference_probability=Decimal("0.6"),
            now=NOW,
            stale_after_ms=1,
            maximum_reference_age_ms=5_000,
            reference_age_ms=0,
            reference_snapshot_id=Identifier("ref:bad-cost"),
            per_share_cost=Decimal(-1),
            relationship_verified=True,
        )
    with pytest.raises(OpportunityError, match="Stale threshold"):
        detect_stale_quote(
            first,
            reference_probability=Decimal("0.6"),
            now=NOW,
            stale_after_ms=0,
            maximum_reference_age_ms=5_000,
            reference_age_ms=0,
            reference_snapshot_id=Identifier("ref:bad-threshold"),
            per_share_cost=Decimal(0),
            relationship_verified=True,
        )
    with pytest.raises(OpportunityError, match="finite nonnegative Decimal"):
        detect_market_making(
            first,
            fair_probability=Decimal("0.5"),
            proposed_bid=Decimal("0.3"),
            proposed_ask=Decimal("0.7"),
            proposed_capacity=Decimal(2),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(-1),
            adverse_selection_allowance=Decimal(0),
            inventory_penalty=Decimal(0),
        )
    assert (
        detect_market_making(
            replace(first, ask_size=Decimal(0)),
            fair_probability=Decimal("0.5"),
            proposed_bid=Decimal("0.4"),
            proposed_ask=Decimal("0.8"),
            proposed_capacity=Decimal(2),
            now=NOW,
            maximum_age_ms=5_000,
            per_share_cost=Decimal(0),
            adverse_selection_allowance=Decimal(0),
            inventory_penalty=Decimal(0),
        )
        is not None
    )
    assert (
        detect_internal_complement(
            first,
            quote(Venue.SUSQ, ask="0.30", market_ref=":no"),
            now=NOW,
            maximum_age_ms=0,
            per_share_cost=Decimal(0),
            complement_verified=True,
            atomic_or_bounded_legging=True,
        )
        is None
    )


def test_candidate_identity_includes_all_evidence_and_handles_long_source_ids() -> None:
    target = quote(Venue.SUSQ, event="x" * 128)
    reference = quote(Venue.KALSHI, bid="0.50", ask="0.60", event="reference:first")
    kwargs: dict[str, Any] = dict(
        now=NOW, maximum_age_ms=5000, per_share_cost=Decimal(0), payoff_equivalence_verified=True
    )
    first = detect_relative_value(target, reference, **kwargs)
    repeat = detect_relative_value(target, reference, **kwargs)
    updated = detect_relative_value(
        target, replace(reference, event_id=Identifier("reference:second")), **kwargs
    )
    assert first is not None and updated is not None
    assert first == repeat
    assert len(first.opportunity_id.value) <= 128
    assert first.opportunity_id != updated.opportunity_id
    changed_cost = detect_relative_value(
        target, reference, **dict(kwargs, per_share_cost=Decimal("0.01"))
    )
    assert changed_cost is not None and changed_cost.opportunity_id != first.opportunity_id


def test_all_detectors_ignore_ambient_decimal_context() -> None:
    from decimal import Inexact, localcontext

    target = quote(Venue.SUSQ)
    reference = quote(Venue.KALSHI, bid="0.50", ask="0.60")
    common: dict[str, Any] = dict(now=NOW, maximum_age_ms=5000, per_share_cost=Decimal("0.001"))
    calls: tuple[Callable[[], OpportunityCandidate | None], ...] = (
        lambda: detect_relative_value(
            target, reference, payoff_equivalence_verified=True, **common
        ),
        lambda: detect_internal_complement(
            target,
            quote(Venue.SUSQ, market_ref=":no"),
            complement_verified=True,
            atomic_or_bounded_legging=False,
            **common,
        ),
        lambda: detect_complete_set(
            (target, quote(Venue.SUSQ, OTHER)),
            outcomes_verified=True,
            atomic_or_bounded_legging=False,
            **common,
        ),
        lambda: detect_logical_bound(
            quote(Venue.SUSQ, bid="0.8", ask="0.9"),
            quote(Venue.SUSQ, OTHER),
            subset_relation_verified=True,
            legging_bounded=False,
            **common,
        ),
        lambda: detect_market_making(
            target,
            fair_probability=Decimal("0.5"),
            proposed_bid=Decimal("0.3"),
            proposed_ask=Decimal("0.6"),
            proposed_capacity=Decimal(1),
            adverse_selection_allowance=Decimal("0.01"),
            inventory_penalty=Decimal("0.01"),
            **common,
        ),
        lambda: detect_stale_quote(
            quote(Venue.SUSQ, age_ms=2000),
            reference_probability=Decimal("0.55"),
            now=NOW,
            stale_after_ms=1000,
            maximum_reference_age_ms=5000,
            reference_age_ms=0,
            reference_snapshot_id=Identifier("ref:1"),
            per_share_cost=Decimal("0.001"),
            relationship_verified=True,
        ),
    )
    expected = tuple(call() for call in calls)
    assert all(item is not None for item in expected)
    with localcontext() as context:
        context.prec = 1
        context.Emax = 1
        context.Emin = -1
        context.traps[Inexact] = True
        assert tuple(call() for call in calls) == expected


def test_candidate_collections_cannot_be_mutated_after_validation() -> None:
    candidate = detect_relative_value(
        quote(Venue.SUSQ),
        quote(Venue.KALSHI, bid="0.5", ask="0.6"),
        now=NOW,
        maximum_age_ms=5000,
        per_share_cost=Decimal(0),
        payoff_equivalence_verified=True,
    )
    assert candidate is not None
    with pytest.raises(OpportunityError, match="immutable tuples"):
        replace(candidate, required_legs=cast(Any, list(candidate.required_legs)))
    with pytest.raises(OpportunityError, match="immutable pairs"):
        replace(candidate, payoff_by_scenario=cast(Any, (["win", Decimal(1)],)))


@pytest.mark.parametrize("count", [3, 4, 5])
def test_complete_set_bounds_every_partial_fill_subset(count: int) -> None:
    from itertools import product

    quotes = tuple(
        quote(Venue.SUSQ, replace(MARKET, district=f"{i:02d}"), bid="0.01", ask="0.10")
        for i in range(count)
    )
    candidate = detect_complete_set(
        quotes,
        now=NOW,
        maximum_age_ms=5000,
        per_share_cost=Decimal("0.01"),
        outcomes_verified=True,
        atomic_or_bounded_legging=False,
    )
    assert candidate is not None
    worst = min(payoff for _, payoff in candidate.payoff_by_scenario)
    all_payoffs = [
        Decimal(fills[winner]) - Decimal("0.11") * sum(fills)
        for winner in range(count)
        for fills in product((0, 1), repeat=count)
    ]
    assert worst == min(all_payoffs)
