from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Venue
from susqali.valuation.reference import (
    ExclusionReason,
    ReferenceBlendConfig,
    ValuationError,
    blend_reference_quotes,
)

NOW = datetime(2026, 9, 29, 20, tzinfo=UTC)
MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
BASE_CONFIG = ReferenceBlendConfig(
    maximum_age_ms=5_000,
    age_decay_tau_ms=2_500,
    sigma_epsilon=Decimal("0.0001"),
    venue_reliability=((Venue.KALSHI, Decimal(1)), (Venue.POLYMARKET, Decimal(1))),
    decimal_precision=50,
)


def quote(
    venue: Venue,
    midpoint_ticks: int,
    *,
    half_spread_ticks: int = 10_000,
    age_ms: int = 0,
    size: Decimal = Decimal("10"),
    status: SourceStatus = SourceStatus.HEALTHY,
) -> MarketDataQuote:
    observed = NOW - timedelta(milliseconds=age_ms)
    return MarketDataQuote(
        Identifier(f"{venue.value}:event"),
        MARKET,
        venue,
        Identifier(f"{venue.value}:market"),
        Price(midpoint_ticks - half_spread_ticks),
        Price(midpoint_ticks + half_spread_ticks),
        size,
        size,
        observed,
        observed,
        status,
        1,
    )


def test_hand_calculated_equal_weight_log_odds_blend_is_half() -> None:
    result = blend_reference_quotes(
        (quote(Venue.KALSHI, 250_000), quote(Venue.POLYMARKET, 750_000)),
        now=NOW,
        config=BASE_CONFIG,
    )
    assert result.fair_probability == Decimal("0.5")
    assert len(result.estimates) == 2
    assert all(estimate.exclusion is None for estimate in result.estimates)
    assert result.estimates[0].weight == result.estimates[1].weight


def test_single_venue_blend_returns_fresh_midpoint() -> None:
    result = blend_reference_quotes((quote(Venue.KALSHI, 625_000),), now=NOW, config=BASE_CONFIG)
    assert result.fair_probability == Decimal("0.625")


def test_fresher_venue_gets_more_weight_and_pulls_blend_towards_it() -> None:
    config = replace(BASE_CONFIG, age_decay_tau_ms=1_000)
    result = blend_reference_quotes(
        (
            quote(Venue.KALSHI, 750_000),
            quote(Venue.POLYMARKET, 250_000, age_ms=2_000),
        ),
        now=NOW,
        config=config,
    )
    kalshi, poly = result.estimates
    assert kalshi.weight > poly.weight
    assert result.fair_probability is not None
    assert Decimal("0.5") < result.fair_probability < Decimal("0.75")


@pytest.mark.parametrize(
    ("input_quote", "reason"),
    [
        (quote(Venue.SUSQ, 500_000), ExclusionReason.NOT_REFERENCE_VENUE),
        (
            quote(Venue.KALSHI, 500_000, status=SourceStatus.DEGRADED),
            ExclusionReason.UNHEALTHY,
        ),
        (quote(Venue.KALSHI, 500_000, age_ms=5_001), ExclusionReason.STALE_OR_FUTURE),
        (quote(Venue.KALSHI, 500_000, age_ms=-1), ExclusionReason.STALE_OR_FUTURE),
        (quote(Venue.KALSHI, 500_000, size=Decimal(0)), ExclusionReason.ZERO_TOP_DEPTH),
    ],
)
def test_unsafe_or_ineligible_sources_are_excluded(
    input_quote: MarketDataQuote, reason: ExclusionReason
) -> None:
    result = blend_reference_quotes((input_quote,), now=NOW, config=BASE_CONFIG)
    assert result.fair_probability is None
    assert result.estimates[0].exclusion == reason
    assert result.estimates[0].weight == 0


def test_duplicate_venue_inputs_and_bad_configuration_are_rejected() -> None:
    same_venue = (quote(Venue.KALSHI, 400_000), quote(Venue.KALSHI, 600_000))
    with pytest.raises(ValuationError, match="one quote per venue"):
        blend_reference_quotes(same_venue, now=NOW, config=BASE_CONFIG)
    mismapped = replace(
        quote(Venue.POLYMARKET, 600_000),
        market=MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "03", Party.DEMOCRATIC),
    )
    with pytest.raises(ValuationError, match="one canonical market"):
        blend_reference_quotes(
            (quote(Venue.KALSHI, 400_000), mismapped), now=NOW, config=BASE_CONFIG
        )
    with pytest.raises(ValuationError, match="positive"):
        replace(BASE_CONFIG, age_decay_tau_ms=0)
    with pytest.raises(ValuationError, match="regularizer"):
        replace(BASE_CONFIG, sigma_epsilon=Decimal(0))


def test_reference_config_and_empty_or_malformed_blend_inputs_fail_closed() -> None:
    with pytest.raises(ValuationError, match="positive"):
        replace(BASE_CONFIG, maximum_age_ms=0)
    with pytest.raises(ValuationError, match="time constant"):
        replace(BASE_CONFIG, age_decay_tau_ms=0)
    with pytest.raises(ValuationError, match="precision"):
        replace(BASE_CONFIG, decimal_precision=10)
    with pytest.raises(ValuationError, match="both reference venues"):
        replace(BASE_CONFIG, venue_reliability=((Venue.KALSHI, Decimal(1)),))
    with pytest.raises(ValuationError, match="positive Decimal"):
        replace(
            BASE_CONFIG,
            venue_reliability=((Venue.KALSHI, Decimal(0)), (Venue.POLYMARKET, Decimal(1))),
        )
    with pytest.raises(ValuationError, match="typed reference blend"):
        blend_reference_quotes((), now=NOW, config=None)  # type: ignore[arg-type]
    with pytest.raises(ValuationError, match="timezone-aware"):
        blend_reference_quotes((), now=datetime(2026, 9, 29, 20), config=BASE_CONFIG)
    empty = blend_reference_quotes((), now=NOW, config=BASE_CONFIG)
    assert empty.fair_probability is None and empty.market is None


def test_incomplete_and_locked_reference_books_are_excluded() -> None:
    base = quote(Venue.KALSHI, 500_000)
    incomplete = replace(base, best_ask=None, ask_size=Decimal(0))
    locked = replace(base, best_ask=base.best_bid)
    incomplete_result = blend_reference_quotes((incomplete,), now=NOW, config=BASE_CONFIG)
    locked_result = blend_reference_quotes((locked,), now=NOW, config=BASE_CONFIG)
    assert incomplete_result.estimates[0].exclusion == ExclusionReason.INCOMPLETE_BOOK
    assert locked_result.estimates[0].exclusion == ExclusionReason.LOCKED_OR_CROSSED


@given(st.integers(min_value=1_001, max_value=998_999))
def test_equal_weight_complementary_quotes_blend_to_half(midpoint_ticks: int) -> None:
    complement_ticks = 1_000_000 - midpoint_ticks
    result = blend_reference_quotes(
        (
            quote(Venue.KALSHI, midpoint_ticks, half_spread_ticks=1_000),
            quote(Venue.POLYMARKET, complement_ticks, half_spread_ticks=1_000),
        ),
        now=NOW,
        config=BASE_CONFIG,
    )
    assert result.fair_probability is not None
    assert abs(result.fair_probability - Decimal("0.5")) < Decimal("1e-45")
