"""Initial Kalshi/Polymarket reference probability blend (research only)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from enum import StrEnum

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import DomainError, MarketKey, Venue, utc


class ValuationError(ValueError):
    """Invalid blend configuration or duplicate source input."""


@dataclass(frozen=True, slots=True)
class ReferenceBlendConfig:
    """Explicit initial weight parameters; all price/liquidity inputs are exact."""

    maximum_age_ms: int
    age_decay_tau_ms: int
    sigma_epsilon: Decimal
    venue_reliability: tuple[tuple[Venue, Decimal], ...]
    decimal_precision: int

    def __post_init__(self) -> None:
        if type(self.maximum_age_ms) is not int or self.maximum_age_ms <= 0:
            raise ValuationError("Maximum reference age must be positive")
        if type(self.age_decay_tau_ms) is not int or self.age_decay_tau_ms <= 0:
            raise ValuationError("Age decay time constant must be positive")
        if (
            not isinstance(self.sigma_epsilon, Decimal)
            or not self.sigma_epsilon.is_finite()
            or self.sigma_epsilon <= 0
        ):
            raise ValuationError("Spread regularizer must be a positive Decimal")
        if type(self.decimal_precision) is not int or not 28 <= self.decimal_precision <= 100:
            raise ValuationError("Decimal precision must be between 28 and 100")
        if len(self.venue_reliability) != 2:
            raise ValuationError("Reliability must configure both reference venues")
        entries = dict(self.venue_reliability)
        if set(entries) != {Venue.KALSHI, Venue.POLYMARKET}:
            raise ValuationError("Reliability must configure Kalshi and Polymarket")
        if any(
            not isinstance(value, Decimal) or not value.is_finite() or value <= 0
            for value in entries.values()
        ):
            raise ValuationError("Venue reliability must be a positive Decimal")


class ExclusionReason(StrEnum):
    NOT_REFERENCE_VENUE = "not_reference_venue"
    UNHEALTHY = "unhealthy"
    STALE_OR_FUTURE = "stale_or_future"
    INCOMPLETE_BOOK = "incomplete_book"
    LOCKED_OR_CROSSED = "locked_or_crossed"
    ZERO_TOP_DEPTH = "zero_top_depth"


@dataclass(frozen=True, slots=True)
class VenueEstimate:
    venue: Venue
    probability: Decimal | None
    spread: Decimal | None
    weight: Decimal
    age_ms: int | None
    exclusion: ExclusionReason | None


@dataclass(frozen=True, slots=True)
class ReferenceValuation:
    evaluated_at: datetime
    market: MarketKey | None
    fair_probability: Decimal | None
    estimates: tuple[VenueEstimate, ...]


def _age_ms(now: datetime, observed: datetime) -> int:
    delta = now - observed
    return (delta.days * 86_400_000) + (delta.seconds * 1_000) + (delta.microseconds // 1_000)


def _excluded(quote: MarketDataQuote, reason: ExclusionReason, age: int | None) -> VenueEstimate:
    return VenueEstimate(quote.venue, None, None, Decimal(0), age, reason)


def blend_reference_quotes(
    quotes: tuple[MarketDataQuote, ...],
    *,
    now: datetime,
    config: ReferenceBlendConfig,
) -> ReferenceValuation:
    """Estimate and blend fresh Kalshi/Polymarket midpoints in log-odds space.

    Initial model: per-venue midpoint; top-side liquidity is the smaller of
    displayed bid/ask sizes; sigma is half the displayed spread; weight is
    ``liquidity * exp(-age/tau) * reliability / (sigma**2 + epsilon)``.
    This is an explicitly provisional research estimator, not a calibrated
    probability or trade recommendation. Susquehanna remains a target venue,
    not an independent reference input.
    """
    if not isinstance(config, ReferenceBlendConfig):
        raise ValuationError("Expected typed reference blend configuration")
    try:
        evaluated_at = utc(now)
    except DomainError:
        raise ValuationError("Evaluation time must be timezone-aware") from None
    if len({quote.market for quote in quotes}) > 1:
        raise ValuationError("Reference quotes must share one canonical market")
    if len({quote.venue for quote in quotes}) != len(quotes):
        raise ValuationError("At most one quote per venue is allowed")

    reliability = dict(config.venue_reliability)
    with localcontext() as context:
        context.prec = config.decimal_precision
        estimates: list[VenueEstimate] = []
        weighted_log_odds = Decimal(0)
        total_weight = Decimal(0)

        for quote in sorted(quotes, key=lambda item: item.venue.value):
            if quote.venue not in reliability:
                estimates.append(_excluded(quote, ExclusionReason.NOT_REFERENCE_VENUE, None))
                continue
            if quote.status != SourceStatus.HEALTHY:
                estimates.append(_excluded(quote, ExclusionReason.UNHEALTHY, None))
                continue
            ages = (
                _age_ms(evaluated_at, quote.event_timestamp),
                _age_ms(evaluated_at, quote.received_timestamp),
            )
            age = max(ages)
            if any(age_part < 0 or age_part > config.maximum_age_ms for age_part in ages):
                estimates.append(_excluded(quote, ExclusionReason.STALE_OR_FUTURE, age))
                continue
            bid, ask = quote.best_bid, quote.best_ask
            if bid is None or ask is None:
                estimates.append(_excluded(quote, ExclusionReason.INCOMPLETE_BOOK, age))
                continue
            if bid >= ask:
                estimates.append(_excluded(quote, ExclusionReason.LOCKED_OR_CROSSED, age))
                continue
            liquidity = min(quote.bid_size, quote.ask_size)
            if liquidity <= 0:
                estimates.append(_excluded(quote, ExclusionReason.ZERO_TOP_DEPTH, age))
                continue
            midpoint = (bid.decimal() + ask.decimal()) / Decimal(2)
            if not Decimal(0) < midpoint < Decimal(1):
                # A strictly open, in-range binary book cannot have a boundary
                # midpoint; retain the guard as an invariant check.
                raise ValuationError("A valid binary book produced an extreme midpoint")

            spread = ask.decimal() - bid.decimal()
            sigma = spread / Decimal(2)
            weight = (
                liquidity
                * (-(Decimal(age) / Decimal(config.age_decay_tau_ms))).exp()
                * reliability[quote.venue]
                / (sigma * sigma + config.sigma_epsilon)
            )
            # Subtract logs rather than taking ln(p/(1-p)); this preserves
            # exact complement symmetry at the configured Decimal precision.
            log_odds = midpoint.ln() - (Decimal(1) - midpoint).ln()
            weighted_log_odds += weight * log_odds
            total_weight += weight
            estimates.append(VenueEstimate(quote.venue, midpoint, spread, weight, age, None))

        fair = None
        if total_weight > 0:
            accepted_probabilities = [
                estimate.probability
                for estimate in estimates
                if estimate.exclusion is None and estimate.probability is not None
            ]
            if accepted_probabilities and all(
                probability == accepted_probabilities[0] for probability in accepted_probabilities
            ):
                fair = accepted_probabilities[0]
            else:
                mean_log_odds = weighted_log_odds / total_weight
                fair = Decimal(1) / (Decimal(1) + (-mean_log_odds).exp())
        market = quotes[0].market if quotes else None
        return ReferenceValuation(evaluated_at, market, fair, tuple(estimates))
