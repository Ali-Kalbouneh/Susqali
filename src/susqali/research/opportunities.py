"""Pure, research-only opportunity records and payoff-aware detectors."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import DomainError, Identifier, MarketKey, Venue, utc


class OpportunityError(ValueError):
    """Invalid candidate inputs or detector assumptions."""


class OpportunityType(StrEnum):
    COMPLEMENT = "internal_complement"
    COMPLETE_SET = "complete_set"
    LOGICAL_BOUND = "logical_bound"
    STALE_QUOTE = "stale_quote"
    MARKET_MAKING = "market_making"
    RELATIVE_VALUE = "relative_value"


class ContractSide(StrEnum):
    YES = "yes"
    NO = "no"


@dataclass(frozen=True, slots=True)
class OpportunityLeg:
    market: MarketKey
    venue: Venue
    venue_market_id: Identifier
    side: ContractSide
    price: Decimal
    capacity: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.market, MarketKey) or not isinstance(self.venue, Venue):
            raise OpportunityError("Opportunity leg identity must be canonical")
        if not isinstance(self.venue_market_id, Identifier):
            raise OpportunityError("Opportunity leg market identifier must be validated")
        if not isinstance(self.side, ContractSide):
            raise OpportunityError("Opportunity leg side must be explicit")
        if not _bounded(self.price, Decimal(0), Decimal(1)):
            raise OpportunityError("Opportunity leg price must be a Decimal in [0, 1]")
        if not _bounded(self.capacity, Decimal(0), None) or self.capacity == 0:
            raise OpportunityError("Opportunity leg capacity must be positive")


@dataclass(frozen=True, slots=True)
class OpportunityCandidate:
    """Common audit record; authority is deliberately fixed to research."""

    opportunity_id: Identifier
    detector_name: str
    detector_version: str
    opportunity_type: OpportunityType
    required_legs: tuple[OpportunityLeg, ...]
    expected_edge: Decimal
    payoff_by_scenario: tuple[tuple[str, Decimal], ...]
    confidence: Decimal
    estimated_fill_probability: Decimal
    estimated_capacity: Decimal
    holding_horizon_seconds: int
    invalidation_condition: str
    execution_assumptions: tuple[str, ...]
    evidence_snapshot_ids: tuple[Identifier, ...]
    status: str
    created_at: datetime
    payoff_guaranteed_across_modeled_scenarios: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.opportunity_id, Identifier):
            raise OpportunityError("Candidate identifier must be validated")
        if not self.detector_name or not self.detector_version:
            raise OpportunityError("Detector name and version are required")
        if not isinstance(self.opportunity_type, OpportunityType):
            raise OpportunityError("Candidate type must be explicit")
        if any(
            type(items) is not tuple
            for items in (
                self.required_legs,
                self.payoff_by_scenario,
                self.execution_assumptions,
                self.evidence_snapshot_ids,
            )
        ):
            raise OpportunityError("Candidate collections must be immutable tuples")
        if any(type(item) is not tuple or len(item) != 2 for item in self.payoff_by_scenario):
            raise OpportunityError("Payoff scenarios must be immutable pairs")
        if not self.required_legs or any(
            not isinstance(leg, OpportunityLeg) for leg in self.required_legs
        ):
            raise OpportunityError("Candidate requires validated execution legs")
        if not _bounded(self.expected_edge, None, None):
            raise OpportunityError("Expected edge must be a finite Decimal")
        if not self.payoff_by_scenario or any(
            not name or not _bounded(payoff, None, None) for name, payoff in self.payoff_by_scenario
        ):
            raise OpportunityError("Candidate requires finite, named payoff scenarios")
        if len({name for name, _ in self.payoff_by_scenario}) != len(self.payoff_by_scenario):
            raise OpportunityError("Payoff scenario names must be unique")
        for value, label in (
            (self.confidence, "confidence"),
            (self.estimated_fill_probability, "fill probability"),
        ):
            if not _bounded(value, Decimal(0), Decimal(1)):
                raise OpportunityError(f"Candidate {label} must be in [0, 1]")
        if not _bounded(self.estimated_capacity, Decimal(0), None):
            raise OpportunityError("Candidate capacity must be nonnegative")
        if type(self.holding_horizon_seconds) is not int or self.holding_horizon_seconds < 0:
            raise OpportunityError("Holding horizon must be a nonnegative integer")
        if not self.invalidation_condition or not self.execution_assumptions:
            raise OpportunityError("Candidate requires invalidation and execution assumptions")
        if not self.evidence_snapshot_ids or any(
            not isinstance(item, Identifier) for item in self.evidence_snapshot_ids
        ):
            raise OpportunityError("Candidate requires validated evidence identifiers")
        if self.status != "research":
            raise OpportunityError("Detectors can emit research candidates only")
        if type(self.payoff_guaranteed_across_modeled_scenarios) is not bool:
            raise OpportunityError("Payoff guarantee flag must be boolean")
        if self.payoff_guaranteed_across_modeled_scenarios and not (
            all(value >= 0 for _, value in self.payoff_by_scenario)
            and any(value > 0 for _, value in self.payoff_by_scenario)
        ):
            raise OpportunityError("Guaranteed payoff scenarios must be nonnegative and profitable")
        try:
            object.__setattr__(self, "created_at", utc(self.created_at))
        except DomainError:
            raise OpportunityError("Candidate creation time must be timezone-aware") from None


def _bounded(value: Decimal, lower: Decimal | None, upper: Decimal | None) -> bool:
    return (
        isinstance(value, Decimal)
        and value.is_finite()
        and len(value.as_tuple().digits) <= 36
        and isinstance(exponent := value.as_tuple().exponent, int)
        and -18 <= exponent <= 18
        and value.adjusted() <= 18
        and (lower is None or value >= lower)
        and (upper is None or value <= upper)
    )


def _price(quote: MarketDataQuote, side: ContractSide) -> Decimal | None:
    if side is ContractSide.YES:
        return quote.best_ask.decimal() if quote.best_ask is not None else None
    return quote.best_bid.complement().decimal() if quote.best_bid is not None else None


def _healthy_fresh(quote: MarketDataQuote, now: datetime, maximum_age_ms: int) -> bool:
    try:
        return quote.status is SourceStatus.HEALTHY and quote.is_fresh(now, maximum_age_ms)
    except DomainError:
        return False


def _candidate(
    *,
    name: str,
    kind: OpportunityType,
    legs: tuple[OpportunityLeg, ...],
    edge: Decimal,
    scenarios: tuple[tuple[str, Decimal], ...],
    capacity: Decimal,
    now: datetime,
    evidence: tuple[Identifier, ...],
    assumptions: tuple[str, ...],
    invalidation: str,
    guaranteed: bool = False,
    fill_probability: Decimal = Decimal("0.5"),
) -> OpportunityCandidate:
    identity = {
        "name": name,
        "version": "2",
        "kind": kind.value,
        "legs": [
            (
                leg.market.stable_key(),
                leg.venue.value,
                leg.venue_market_id.value,
                leg.side.value,
                str(leg.price),
                str(leg.capacity),
            )
            for leg in legs
        ],
        "edge": str(edge),
        "scenarios": [(key, str(value)) for key, value in scenarios],
        "capacity": str(capacity),
        "now": utc(now).isoformat(),
        "evidence": [item.value for item in evidence],
        "assumptions": assumptions,
        "invalidation": invalidation,
        "guaranteed": guaranteed,
        "fill_probability": str(fill_probability),
    }
    digest = sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return OpportunityCandidate(
        opportunity_id=Identifier(f"research:{digest}"),
        detector_name=name,
        detector_version="2",
        opportunity_type=kind,
        required_legs=legs,
        expected_edge=edge,
        payoff_by_scenario=scenarios,
        confidence=Decimal("0.5"),
        estimated_fill_probability=fill_probability,
        estimated_capacity=capacity,
        holding_horizon_seconds=0,
        invalidation_condition=invalidation,
        execution_assumptions=assumptions,
        evidence_snapshot_ids=evidence,
        status="research",
        created_at=now,
        payoff_guaranteed_across_modeled_scenarios=guaranteed,
    )


@decimal_calculation
def detect_internal_complement(
    yes_quote: MarketDataQuote,
    no_quote: MarketDataQuote,
    *,
    now: datetime,
    maximum_age_ms: int,
    per_share_cost: Decimal,
    complement_verified: bool,
    atomic_or_bounded_legging: bool,
) -> OpportunityCandidate | None:
    """Buy both binary sides only when the verified payoff exceeds all costs."""
    if type(complement_verified) is not bool or type(atomic_or_bounded_legging) is not bool:
        raise OpportunityError("Complement and legging assumptions must be explicit booleans")
    if not _bounded(per_share_cost, Decimal(0), None):
        raise OpportunityError("Per-share cost must be a finite nonnegative Decimal")
    if not complement_verified or any(q.venue is not Venue.SUSQ for q in (yes_quote, no_quote)):
        return None
    if (
        yes_quote.market != no_quote.market
        or yes_quote.venue_market_id == no_quote.venue_market_id
        or not all(_healthy_fresh(q, now, maximum_age_ms) for q in (yes_quote, no_quote))
    ):
        return None
    yes, no = _price(yes_quote, ContractSide.YES), _price(no_quote, ContractSide.YES)
    if yes is None or no is None:
        return None
    total_cost = yes + no + per_share_cost * 2
    profit = Decimal(1) - total_cost
    capacity = min(yes_quote.ask_size, no_quote.ask_size)
    if profit <= 0 or capacity <= 0:
        return None
    legs = (
        OpportunityLeg(
            yes_quote.market,
            yes_quote.venue,
            yes_quote.venue_market_id,
            ContractSide.YES,
            yes,
            capacity,
        ),
        OpportunityLeg(
            no_quote.market, no_quote.venue, no_quote.venue_market_id, ContractSide.NO, no, capacity
        ),
    )
    scenarios: tuple[tuple[str, Decimal], ...] = (("yes_wins", profit), ("no_wins", profit))
    assumptions = [
        "Separate YES/NO listings are exact complements",
        "Both displayed asks fill at quoted depth",
    ]
    if not atomic_or_bounded_legging:
        scenarios += (
            ("only_yes_fills_then_no_wins", -yes - per_share_cost),
            ("only_no_fills_then_yes_wins", -no - per_share_cost),
        )
        assumptions.append("Either leg may fill alone and lose its full cost")
    else:
        assumptions.append("Atomic execution or a reviewed legging bound covers partial fills")
    return _candidate(
        name="internal-complement",
        kind=OpportunityType.COMPLEMENT,
        legs=legs,
        edge=profit,
        scenarios=scenarios,
        capacity=capacity,
        now=now,
        evidence=(yes_quote.event_id, no_quote.event_id),
        assumptions=tuple(assumptions),
        invalidation=(
            "Either side price, depth, health, or verified settlement relationship changes"
        ),
        guaranteed=atomic_or_bounded_legging,
    )


@decimal_calculation
def detect_complete_set(
    quotes: tuple[MarketDataQuote, ...],
    *,
    now: datetime,
    maximum_age_ms: int,
    per_share_cost: Decimal,
    outcomes_verified: bool,
    atomic_or_bounded_legging: bool,
) -> OpportunityCandidate | None:
    """Research a mutually exclusive/exhaustive YES basket; caller proves its outcomes."""
    if type(outcomes_verified) is not bool or type(atomic_or_bounded_legging) is not bool:
        raise OpportunityError("Outcome and legging assumptions must be explicit booleans")
    if not _bounded(per_share_cost, Decimal(0), None):
        raise OpportunityError("Per-share cost must be a finite nonnegative Decimal")
    if not outcomes_verified or len(quotes) < 2:
        return None
    if any(quote.venue is not Venue.SUSQ for quote in quotes):
        return None
    if len({quote.market for quote in quotes}) != len(quotes):
        return None
    if any(not _healthy_fresh(quote, now, maximum_age_ms) for quote in quotes):
        return None
    asks = tuple(_price(quote, ContractSide.YES) for quote in quotes)
    if any(price is None for price in asks):
        return None
    prices = tuple(price for price in asks if price is not None)
    cost = sum(prices, Decimal(0)) + per_share_cost * len(prices)
    profit = Decimal(1) - cost
    capacity = min(quote.ask_size for quote in quotes)
    if profit <= 0 or capacity <= 0:
        return None
    legs = tuple(
        OpportunityLeg(q.market, q.venue, q.venue_market_id, ContractSide.YES, price, capacity)
        for q, price in zip(quotes, prices, strict=True)
    )
    scenarios = tuple((f"outcome_{index}_wins", Decimal(1) - cost) for index in range(len(quotes)))
    partial_risk: tuple[str, ...] = (
        "All legs fill at displayed asks and verified outcomes are exhaustive",
    )
    partial_risk += (
        ("Legging risk is bounded by caller-provided execution assumptions",)
        if atomic_or_bounded_legging
        else ("Partial fills can lose the full unmatched-leg cost; not a locked arbitrage",)
    )
    if not atomic_or_bounded_legging:
        scenarios += tuple(
            (f"only_leg_{index}_fills_then_other_wins", -price - per_share_cost)
            for index, price in enumerate(prices)
        )
        if len(prices) > 2:
            # For each winner the worst partial fill buys every losing leg and
            # misses the winner. This bounds all subsets without 2**N scenarios.
            scenarios += tuple(
                (f"all_losing_legs_fill_outcome_{index}_wins", -(cost - price - per_share_cost))
                for index, price in enumerate(prices)
            )
    return _candidate(
        name="verified-complete-set",
        kind=OpportunityType.COMPLETE_SET,
        legs=legs,
        edge=profit,
        scenarios=scenarios,
        capacity=capacity,
        now=now,
        evidence=tuple(quote.event_id for quote in quotes),
        assumptions=partial_risk,
        invalidation="Outcome set, any executable ask, capacity, or legging bound changes",
        guaranteed=atomic_or_bounded_legging,
        fill_probability=Decimal("0.5") if not atomic_or_bounded_legging else Decimal(1),
    )


@decimal_calculation
def detect_logical_bound(
    subset: MarketDataQuote,
    superset: MarketDataQuote,
    *,
    now: datetime,
    maximum_age_ms: int,
    per_share_cost: Decimal,
    subset_relation_verified: bool,
    legging_bounded: bool,
) -> OpportunityCandidate | None:
    """Buy superset YES plus subset NO where a verified implication guarantees >=1 payout."""
    if type(subset_relation_verified) is not bool or type(legging_bounded) is not bool:
        raise OpportunityError("Logical relationship and legging assumptions must be explicit")
    if not _bounded(per_share_cost, Decimal(0), None):
        raise OpportunityError("Per-share cost must be a finite nonnegative Decimal")
    if (
        not subset_relation_verified
        or subset.venue is not Venue.SUSQ
        or superset.venue is not Venue.SUSQ
    ):
        return None
    if subset.market == superset.market or not all(
        _healthy_fresh(q, now, maximum_age_ms) for q in (subset, superset)
    ):
        return None
    no_subset, yes_superset = _price(subset, ContractSide.NO), _price(superset, ContractSide.YES)
    if no_subset is None or yes_superset is None:
        return None
    total = no_subset + yes_superset + per_share_cost * 2
    profit = Decimal(1) - total
    capacity = min(subset.bid_size, superset.ask_size)
    if profit <= 0 or capacity <= 0:
        return None
    legs = (
        OpportunityLeg(
            subset.market,
            subset.venue,
            subset.venue_market_id,
            ContractSide.NO,
            no_subset,
            capacity,
        ),
        OpportunityLeg(
            superset.market,
            superset.venue,
            superset.venue_market_id,
            ContractSide.YES,
            yes_superset,
            capacity,
        ),
    )
    return _candidate(
        name="verified-logical-bound",
        kind=OpportunityType.LOGICAL_BOUND,
        legs=legs,
        edge=profit,
        scenarios=(
            ("subset_true", profit),
            ("superset_only_true", Decimal(2) - total),
            ("both_false", profit),
        )
        + (
            (
                ("only_subset_no_fills_subset_true", -no_subset - per_share_cost),
                ("only_subset_no_fills_subset_false", Decimal(1) - no_subset - per_share_cost),
                (
                    "only_superset_yes_fills_superset_true",
                    Decimal(1) - yes_superset - per_share_cost,
                ),
                ("only_superset_yes_fills_superset_false", -yes_superset - per_share_cost),
            )
            if not legging_bounded
            else ()
        ),
        capacity=capacity,
        now=now,
        evidence=(subset.event_id, superset.event_id),
        assumptions=(
            "Subset implies superset in every permitted settlement state",
            "Both legs fill at shown depth",
        ),
        invalidation=(
            "Logical relationship, either executable price, depth, or settlement basis changes"
        ),
        guaranteed=legging_bounded,
        fill_probability=Decimal(1) if legging_bounded else Decimal("0.5"),
    )


@decimal_calculation
def detect_stale_quote(
    target: MarketDataQuote,
    *,
    reference_probability: Decimal,
    now: datetime,
    stale_after_ms: int,
    maximum_reference_age_ms: int,
    reference_age_ms: int,
    reference_snapshot_id: Identifier,
    per_share_cost: Decimal,
    relationship_verified: bool,
) -> OpportunityCandidate | None:
    """Flag a stale Susquehanna ask only when a recent verified reference supports it."""
    if type(relationship_verified) is not bool:
        raise OpportunityError("Reference relationship must be explicitly verified")
    if not _bounded(reference_probability, Decimal(0), Decimal(1)):
        raise OpportunityError("Reference probability must be a Decimal in [0, 1]")
    if not _bounded(per_share_cost, Decimal(0), None):
        raise OpportunityError("Per-share cost must be a finite nonnegative Decimal")
    if type(stale_after_ms) is not int or stale_after_ms <= 0:
        raise OpportunityError("Stale threshold must be positive")
    if type(maximum_reference_age_ms) is not int or maximum_reference_age_ms <= 0:
        raise OpportunityError("Maximum reference age must be positive")
    if type(reference_age_ms) is not int or not 0 <= reference_age_ms <= maximum_reference_age_ms:
        raise OpportunityError("Reference observation must be within its freshness bound")
    if not isinstance(reference_snapshot_id, Identifier):
        raise OpportunityError("Reference snapshot identifier must be validated")
    if not relationship_verified or target.venue is not Venue.SUSQ or target.best_ask is None:
        return None
    try:
        now_utc = utc(now)
        observed_ages = tuple(
            delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000
            for delta in (now_utc - target.event_timestamp, now_utc - target.received_timestamp)
        )
    except (TypeError, AttributeError, DomainError):
        return None
    if max(observed_ages) < stale_after_ms or not _healthy_fresh(
        target, now, maximum_reference_age_ms
    ):
        return None
    price = target.best_ask.decimal()
    edge = reference_probability - price - per_share_cost
    if edge <= 0 or target.ask_size <= 0:
        return None
    leg = OpportunityLeg(
        target.market,
        target.venue,
        target.venue_market_id,
        ContractSide.YES,
        price,
        target.ask_size,
    )
    return _candidate(
        name="stale-quote-reference-gap",
        kind=OpportunityType.STALE_QUOTE,
        legs=(leg,),
        edge=edge,
        scenarios=(
            ("yes_wins", Decimal(1) - price - per_share_cost),
            ("no_wins", -price - per_share_cost),
        ),
        capacity=target.ask_size,
        now=now,
        evidence=(target.event_id, reference_snapshot_id),
        assumptions=(
            "External reference probability is current and payoff-equivalent",
            "Displayed ask remains executable",
        ),
        invalidation="Target refreshes, reference changes, or relationship validation expires",
    )


@decimal_calculation
def detect_market_making(
    target: MarketDataQuote,
    *,
    fair_probability: Decimal,
    proposed_bid: Decimal,
    proposed_ask: Decimal,
    proposed_capacity: Decimal,
    now: datetime,
    maximum_age_ms: int,
    per_share_cost: Decimal,
    adverse_selection_allowance: Decimal,
    inventory_penalty: Decimal,
) -> OpportunityCandidate | None:
    """Score a single resting side; does not imply queue priority or fill certainty."""
    for value, label in (
        (fair_probability, "fair probability"),
        (proposed_bid, "proposed bid"),
        (proposed_ask, "proposed ask"),
    ):
        if not _bounded(value, Decimal(0), Decimal(1)):
            raise OpportunityError(f"{label} must be a Decimal in [0, 1]")
    if not _bounded(proposed_capacity, Decimal(0), None) or proposed_capacity == 0:
        raise OpportunityError("Proposed market-making capacity must be a positive Decimal")
    for value, label in (
        (per_share_cost, "cost"),
        (adverse_selection_allowance, "adverse selection"),
        (inventory_penalty, "inventory penalty"),
    ):
        if not _bounded(value, Decimal(0), None):
            raise OpportunityError(f"{label} must be a finite nonnegative Decimal")
    if proposed_bid >= proposed_ask:
        raise OpportunityError("Proposed market-making bid must be below ask")
    if target.venue is not Venue.SUSQ or not _healthy_fresh(target, now, maximum_age_ms):
        return None
    bid_edge = (
        fair_probability
        - proposed_bid
        - per_share_cost
        - adverse_selection_allowance
        - inventory_penalty
    )
    ask_edge = (
        proposed_ask
        - fair_probability
        - per_share_cost
        - adverse_selection_allowance
        - inventory_penalty
    )
    if max(bid_edge, ask_edge) <= 0:
        return None
    side, price, edge = (
        (ContractSide.YES, proposed_bid, bid_edge)
        if bid_edge >= ask_edge
        else (ContractSide.NO, Decimal(1) - proposed_ask, ask_edge)
    )
    capacity = proposed_capacity
    leg = OpportunityLeg(target.market, target.venue, target.venue_market_id, side, price, capacity)
    return _candidate(
        name="inventory-aware-maker-side",
        kind=OpportunityType.MARKET_MAKING,
        legs=(leg,),
        edge=edge,
        scenarios=(
            ("chosen_side_wins", Decimal(1) - price - per_share_cost),
            ("chosen_side_loses", -price - per_share_cost),
        ),
        capacity=capacity,
        now=now,
        evidence=(target.event_id,),
        assumptions=(
            "Fair probability is calibrated for this horizon",
            "Queue position and fill selection remain unverified",
        ),
        invalidation="Fair value, inventory penalty, target book, or risk regime changes",
    )


@decimal_calculation
def detect_relative_value(
    target: MarketDataQuote,
    reference: MarketDataQuote,
    *,
    now: datetime,
    maximum_age_ms: int,
    per_share_cost: Decimal,
    payoff_equivalence_verified: bool,
) -> OpportunityCandidate | None:
    """Compare a Susquehanna executable ask with an equivalent external midpoint."""
    if type(payoff_equivalence_verified) is not bool:
        raise OpportunityError("Payoff equivalence must be explicitly verified")
    if not _bounded(per_share_cost, Decimal(0), None):
        raise OpportunityError("Per-share cost must be a finite nonnegative Decimal")
    if not payoff_equivalence_verified or target.venue is not Venue.SUSQ:
        return None
    if reference.venue not in (Venue.KALSHI, Venue.POLYMARKET):
        return None
    if target.market != reference.market or target.best_ask is None:
        return None
    if not all(_healthy_fresh(q, now, maximum_age_ms) for q in (target, reference)):
        return None
    if (
        reference.best_bid is None
        or reference.best_ask is None
        or reference.best_bid >= reference.best_ask
    ):
        return None
    fair = (reference.best_bid.decimal() + reference.best_ask.decimal()) / Decimal(2)
    price = target.best_ask.decimal()
    edge = fair - price - per_share_cost
    if edge <= 0 or target.ask_size <= 0:
        return None
    leg = OpportunityLeg(
        target.market,
        target.venue,
        target.venue_market_id,
        ContractSide.YES,
        price,
        target.ask_size,
    )
    return _candidate(
        name="verified-reference-relative-value",
        kind=OpportunityType.RELATIVE_VALUE,
        legs=(leg,),
        edge=edge,
        scenarios=(
            ("yes_wins", Decimal(1) - price - per_share_cost),
            ("no_wins", -price - per_share_cost),
        ),
        capacity=target.ask_size,
        now=now,
        evidence=(target.event_id, reference.event_id),
        assumptions=(
            "Canonical keys and settlement payoffs match",
            "External midpoint is a diagnostic, not an executable hedge",
        ),
        invalidation="Either book moves, freshness expires, or payoff-equivalence evidence changes",
    )
