"""Explainable uncertainty, executable edges, and binary payoff checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from enum import StrEnum

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import DomainError, MarketKey, Venue, utc
from susqali.valuation.reference import ReferenceValuation, ValuationError


class ContractSide(StrEnum):
    YES = "yes"
    NO = "no"


class EdgeExclusion(StrEnum):
    MAPPING_NOT_APPROVED = "mapping_not_approved"


def complement_probability(probability: Decimal) -> Decimal:
    """Return 1-p without converting through binary floating point."""
    if (
        not isinstance(probability, Decimal)
        or not probability.is_finite()
        or not Decimal(0) <= probability <= Decimal(1)
    ):
        raise ValuationError("Probability must be a finite Decimal in [0, 1]")
    digits = len(probability.as_tuple().digits)
    if digits > 100:
        raise ValuationError("Probability precision exceeds supported bounds")
    with localcontext() as context:
        context.prec = max(28, digits + 2)
        return Decimal(1) - probability


@dataclass(frozen=True, slots=True)
class UncertaintyConfig:
    maximum_age_ms: int
    floor: Decimal
    spread_scale: Decimal
    disagreement_scale: Decimal
    staleness_scale: Decimal
    maximum: Decimal
    decimal_precision: int

    def __post_init__(self) -> None:
        if type(self.maximum_age_ms) is not int or self.maximum_age_ms <= 0:
            raise ValuationError("Uncertainty age bound must be positive")
        values = (
            self.floor,
            self.spread_scale,
            self.disagreement_scale,
            self.staleness_scale,
            self.maximum,
        )
        if any(not isinstance(value, Decimal) or not value.is_finite() for value in values):
            raise ValuationError("Uncertainty parameters must be finite Decimals")
        if not Decimal(0) < self.floor <= self.maximum <= Decimal(1):
            raise ValuationError("Uncertainty bounds must satisfy 0 < floor <= maximum <= 1")
        if any(value < 0 for value in values[1:4]):
            raise ValuationError("Uncertainty penalty scales must be nonnegative")
        if type(self.decimal_precision) is not int or not 28 <= self.decimal_precision <= 100:
            raise ValuationError("Uncertainty precision must be between 28 and 100")


@dataclass(frozen=True, slots=True)
class UncertaintyEstimate:
    market: MarketKey
    evaluated_at: datetime
    value: Decimal
    reference_spread: Decimal
    source_disagreement: Decimal
    staleness_penalty: Decimal
    mapping_penalty: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.market, MarketKey):
            raise ValuationError("Uncertainty market identity must be canonical")
        try:
            object.__setattr__(self, "evaluated_at", utc(self.evaluated_at))
        except DomainError:
            raise ValuationError("Uncertainty time must be timezone-aware") from None
        values = (
            self.value,
            self.reference_spread,
            self.source_disagreement,
            self.staleness_penalty,
            self.mapping_penalty,
        )
        if any(not isinstance(value, Decimal) or not value.is_finite() for value in values):
            raise ValuationError("Uncertainty outputs must be finite Decimals")
        if any(not Decimal(0) <= value <= Decimal(1) for value in values):
            raise ValuationError("Uncertainty outputs must be in [0, 1]")


def estimate_uncertainty(
    reference: ReferenceValuation,
    *,
    now: datetime,
    mapping_penalty: Decimal,
    config: UncertaintyConfig,
) -> UncertaintyEstimate:
    """Apply the spec's conservative max-of-penalties uncertainty model.

    Reference spread is the venue-weighted mean full spread; staleness is the
    oldest accepted event/receipt age normalized by the configured freshness
    bound. Mapping quality is explicit caller input and is never inferred from
    titles or market prices.
    """
    if not isinstance(config, UncertaintyConfig):
        raise ValuationError("Expected typed uncertainty configuration")
    if not isinstance(reference, ReferenceValuation):
        raise ValuationError("Expected typed reference valuation")
    if reference.market is None:
        raise ValuationError("Reference market identity is unavailable")
    try:
        evaluated_at = utc(now)
    except DomainError:
        raise ValuationError("Uncertainty evaluation time must be timezone-aware") from None
    if evaluated_at != reference.evaluated_at:
        raise ValuationError(
            "Reference value must be recomputed at the uncertainty evaluation time"
        )
    if (
        not isinstance(mapping_penalty, Decimal)
        or not mapping_penalty.is_finite()
        or not Decimal(0) <= mapping_penalty <= Decimal(1)
    ):
        raise ValuationError("Mapping penalty must be a Decimal in [0, 1]")
    if reference.fair_probability is None:
        raise ValuationError("Cannot estimate uncertainty without a reference value")
    accepted = [
        item
        for item in reference.estimates
        if item.exclusion is None
        and item.probability is not None
        and item.spread is not None
        and item.weight > 0
        and item.age_ms is not None
    ]
    if not accepted:
        raise ValuationError("Cannot estimate uncertainty without eligible source quotes")
    with localcontext() as context:
        context.prec = config.decimal_precision
        total_weight = sum((item.weight for item in accepted), Decimal(0))
        reference_spread = (
            sum(
                (item.spread * item.weight for item in accepted if item.spread is not None),
                Decimal(0),
            )
            / total_weight
        )
        probabilities = [item.probability for item in accepted if item.probability is not None]
        disagreement = (
            max(probabilities) - min(probabilities) if len(probabilities) > 1 else Decimal(0)
        )
        staleness = min(
            Decimal(1),
            Decimal(max(item.age_ms or 0 for item in accepted)) / Decimal(config.maximum_age_ms),
        )
        raw = max(
            config.floor,
            config.spread_scale * reference_spread,
            config.disagreement_scale * disagreement,
            config.staleness_scale * staleness,
            mapping_penalty,
        )
        value = min(config.maximum, raw)
    return UncertaintyEstimate(
        reference.market,
        evaluated_at,
        value,
        reference_spread,
        disagreement,
        staleness,
        mapping_penalty,
    )


@dataclass(frozen=True, slots=True)
class EdgeConfig:
    maximum_age_ms: int
    per_contract_cost: Decimal
    uncertainty_aversion: Decimal
    minimum_edge: Decimal
    decimal_precision: int

    def __post_init__(self) -> None:
        if type(self.maximum_age_ms) is not int or self.maximum_age_ms <= 0:
            raise ValuationError("Edge age bound must be positive")
        if any(
            not isinstance(value, Decimal) or not value.is_finite()
            for value in (self.per_contract_cost, self.uncertainty_aversion, self.minimum_edge)
        ):
            raise ValuationError("Edge parameters must be finite Decimals")
        if self.per_contract_cost < 0 or self.uncertainty_aversion < 0:
            raise ValuationError("Costs and uncertainty aversion must be nonnegative")
        if not Decimal(0) <= self.minimum_edge <= Decimal(1):
            raise ValuationError("Minimum edge must be in [0, 1]")
        if type(self.decimal_precision) is not int or not 28 <= self.decimal_precision <= 100:
            raise ValuationError("Edge precision must be between 28 and 100")


@dataclass(frozen=True, slots=True)
class SideEdge:
    side: ContractSide
    fair_probability: Decimal
    executable_price: Decimal
    execution_cost: Decimal
    uncertainty_charge: Decimal
    net_edge: Decimal
    exceeds_threshold: bool


@dataclass(frozen=True, slots=True)
class EdgeEvaluation:
    market: MarketKey
    yes: SideEdge | None
    no: SideEdge | None
    exclusion: EdgeExclusion | None = None


def evaluate_executable_edges(
    reference: ReferenceValuation,
    target_quote: MarketDataQuote,
    uncertainty: UncertaintyEstimate,
    *,
    now: datetime,
    config: EdgeConfig,
    mapping_approved: bool,
) -> EdgeEvaluation:
    """Calculate diagnostic YES/NO edges from one healthy, fresh target quote."""
    if not isinstance(config, EdgeConfig) or not isinstance(uncertainty, UncertaintyEstimate):
        raise ValuationError("Expected typed edge inputs")
    if not isinstance(reference, ReferenceValuation) or not isinstance(
        target_quote, MarketDataQuote
    ):
        raise ValuationError("Expected typed market-data valuation inputs")
    if reference.fair_probability is None or reference.market is None:
        raise ValuationError("Reference valuation is unavailable")
    if target_quote.market != reference.market:
        raise ValuationError("Reference and target quotes must share a canonical market")
    if uncertainty.market != reference.market:
        raise ValuationError("Uncertainty estimate belongs to a different canonical market")
    if target_quote.venue != Venue.SUSQ:
        raise ValuationError("Executable target quotes must come from Susquehanna")
    if type(mapping_approved) is not bool:
        raise ValuationError("Mapping approval must be an explicit boolean")
    if not mapping_approved:
        return EdgeEvaluation(target_quote.market, None, None, EdgeExclusion.MAPPING_NOT_APPROVED)
    if target_quote.status != SourceStatus.HEALTHY:
        raise ValuationError("Target quote is not healthy")
    if (
        target_quote.best_bid is not None
        and target_quote.best_ask is not None
        and target_quote.best_bid >= target_quote.best_ask
    ):
        raise ValuationError("Target book is locked or crossed")
    try:
        evaluation_time = utc(now)
        if evaluation_time != reference.evaluated_at or evaluation_time != uncertainty.evaluated_at:
            raise ValuationError("Reference and uncertainty must be evaluated at the same time")
        fresh = target_quote.is_fresh(evaluation_time, config.maximum_age_ms)
    except DomainError:
        raise ValuationError("Target quote has invalid freshness inputs") from None
    if not fresh:
        raise ValuationError("Target quote is stale or future-dated")

    with localcontext() as context:
        context.prec = config.decimal_precision
        fair_yes = reference.fair_probability
        fair_no = complement_probability(fair_yes)
        uncertainty_charge = config.uncertainty_aversion * uncertainty.value

        def side_edge(side: ContractSide, fair: Decimal, price: Decimal) -> SideEdge:
            edge = fair - price - config.per_contract_cost - uncertainty_charge
            return SideEdge(
                side,
                fair,
                price,
                config.per_contract_cost,
                uncertainty_charge,
                edge,
                edge > config.minimum_edge,
            )

        yes = (
            side_edge(ContractSide.YES, fair_yes, target_quote.best_ask.decimal())
            if target_quote.best_ask is not None
            else None
        )
        no_price = (
            complement_probability(target_quote.best_bid.decimal())
            if target_quote.best_bid is not None
            else None
        )
        no = side_edge(ContractSide.NO, fair_no, no_price) if no_price is not None else None
        return EdgeEvaluation(target_quote.market, yes, no)


@dataclass(frozen=True, slots=True)
class CompleteSetAssessment:
    yes_ask: Decimal
    no_ask: Decimal
    total_cost: Decimal
    guaranteed_profit: Decimal
    exceeds_threshold: bool


def assess_complete_set(
    yes_ask: Decimal,
    no_ask: Decimal,
    *,
    yes_cost: Decimal,
    no_cost: Decimal,
    minimum_profit: Decimal,
    decimal_precision: int,
) -> CompleteSetAssessment:
    """Check YES+NO payoffs over both outcomes for a caller-verified complement pair."""
    prices = (yes_ask, no_ask)
    costs = (yes_cost, no_cost, minimum_profit)
    if any(
        not isinstance(value, Decimal)
        or not value.is_finite()
        or not Decimal(0) <= value <= Decimal(1)
        for value in prices
    ):
        raise ValuationError("Complete-set prices must be Decimals in [0, 1]")
    if any(not isinstance(value, Decimal) or not value.is_finite() or value < 0 for value in costs):
        raise ValuationError("Complete-set costs and threshold must be nonnegative Decimals")
    values = (*prices, *costs)
    for value in values:
        parts = value.as_tuple()
        if (
            len(parts.digits) > 36
            or not isinstance(parts.exponent, int)
            or parts.exponent < -18
            or parts.exponent > 18
            or value.adjusted() > 18
        ):
            raise ValuationError("Complete-set numeric input exceeds supported precision")
    if type(decimal_precision) is not int or not 28 <= decimal_precision <= 100:
        raise ValuationError("Complete-set precision must be between 28 and 100")
    with localcontext() as context:
        context.prec = decimal_precision
        total_cost = yes_ask + no_ask + yes_cost + no_cost
        guaranteed_profit = Decimal(1) - total_cost
    return CompleteSetAssessment(
        yes_ask,
        no_ask,
        total_cost,
        guaranteed_profit,
        guaranteed_profit > minimum_profit,
    )
