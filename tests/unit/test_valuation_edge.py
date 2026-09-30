from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Venue
from susqali.valuation.edge import (
    ContractSide,
    EdgeConfig,
    EdgeExclusion,
    UncertaintyConfig,
    UncertaintyEstimate,
    assess_complete_set,
    complement_probability,
    estimate_uncertainty,
    evaluate_executable_edges,
)
from susqali.valuation.reference import (
    ReferenceBlendConfig,
    ReferenceValuation,
    ValuationError,
    blend_reference_quotes,
)

NOW = datetime(2026, 9, 29, 20, tzinfo=UTC)
MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
REF_CONFIG = ReferenceBlendConfig(
    maximum_age_ms=5_000,
    age_decay_tau_ms=2_500,
    sigma_epsilon=Decimal("0.0001"),
    venue_reliability=((Venue.KALSHI, Decimal(1)), (Venue.POLYMARKET, Decimal(1))),
    decimal_precision=50,
)
UNCERTAINTY_CONFIG = UncertaintyConfig(
    maximum_age_ms=5_000,
    floor=Decimal("0.01"),
    spread_scale=Decimal(1),
    disagreement_scale=Decimal(1),
    staleness_scale=Decimal("0.1"),
    maximum=Decimal("0.5"),
    decimal_precision=50,
)
EDGE_CONFIG = EdgeConfig(
    maximum_age_ms=5_000,
    per_contract_cost=Decimal("0.01"),
    uncertainty_aversion=Decimal(2),
    minimum_edge=Decimal("0.01"),
    decimal_precision=50,
)


def quote(
    venue: Venue,
    center_ticks: int,
    half_spread_ticks: int,
    *,
    age_ms: int = 0,
    status: SourceStatus = SourceStatus.HEALTHY,
) -> MarketDataQuote:
    observed = NOW - timedelta(milliseconds=age_ms)
    return MarketDataQuote(
        Identifier(f"{venue.value}:event"),
        MARKET,
        venue,
        Identifier(f"{venue.value}:market"),
        Price(center_ticks - half_spread_ticks),
        Price(center_ticks + half_spread_ticks),
        Decimal("10"),
        Decimal("10"),
        observed,
        observed,
        status,
        1,
    )


def reference_value() -> ReferenceValuation:
    return blend_reference_quotes(
        (quote(Venue.KALSHI, 600_000, 10_000), quote(Venue.POLYMARKET, 600_000, 10_000)),
        now=NOW,
        config=REF_CONFIG,
    )


def uncertainty(mapping_penalty: Decimal = Decimal("0.03")) -> UncertaintyEstimate:
    return estimate_uncertainty(
        reference_value(), now=NOW, mapping_penalty=mapping_penalty, config=UNCERTAINTY_CONFIG
    )


def test_uncertainty_uses_maximum_of_explicit_penalties() -> None:
    result = uncertainty()
    assert result.reference_spread == Decimal("0.02")
    assert result.source_disagreement == 0
    assert result.staleness_penalty == 0
    assert result.mapping_penalty == Decimal("0.03")
    assert result.value == Decimal("0.03")


def test_uncertainty_rejects_reference_not_recomputed_at_evaluation_time() -> None:
    old = replace(reference_value(), evaluated_at=NOW - timedelta(milliseconds=1))
    with pytest.raises(ValuationError, match="recomputed"):
        estimate_uncertainty(old, now=NOW, mapping_penalty=Decimal(0), config=UNCERTAINTY_CONFIG)


def test_uncertainty_rejects_invalid_mapping_penalty_and_zero_floor() -> None:
    with pytest.raises(ValuationError, match="Mapping penalty"):
        estimate_uncertainty(
            reference_value(),
            now=NOW,
            mapping_penalty=Decimal("1.1"),
            config=UNCERTAINTY_CONFIG,
        )
    with pytest.raises(ValuationError, match="floor"):
        replace(UNCERTAINTY_CONFIG, floor=Decimal(0))


def test_uncertainty_config_and_estimator_reject_invalid_contracts() -> None:
    with pytest.raises(ValuationError, match="age bound"):
        replace(UNCERTAINTY_CONFIG, maximum_age_ms=0)
    with pytest.raises(ValuationError, match="finite Decimals"):
        replace(UNCERTAINTY_CONFIG, spread_scale=Decimal("NaN"))
    with pytest.raises(ValuationError, match="nonnegative"):
        replace(UNCERTAINTY_CONFIG, disagreement_scale=Decimal("-1"))
    with pytest.raises(ValuationError, match="precision"):
        replace(UNCERTAINTY_CONFIG, decimal_precision=10)
    with pytest.raises(ValuationError, match="typed uncertainty"):
        estimate_uncertainty(reference_value(), now=NOW, mapping_penalty=Decimal(0), config=None)  # type: ignore[arg-type]
    with pytest.raises(ValuationError, match="typed reference"):
        estimate_uncertainty(None, now=NOW, mapping_penalty=Decimal(0), config=UNCERTAINTY_CONFIG)  # type: ignore[arg-type]
    no_value = replace(reference_value(), fair_probability=None)
    with pytest.raises(ValuationError, match="without a reference"):
        estimate_uncertainty(
            no_value, now=NOW, mapping_penalty=Decimal(0), config=UNCERTAINTY_CONFIG
        )
    no_sources = replace(reference_value(), estimates=())
    with pytest.raises(ValuationError, match="eligible source"):
        estimate_uncertainty(
            no_sources, now=NOW, mapping_penalty=Decimal(0), config=UNCERTAINTY_CONFIG
        )


def test_uncertainty_output_rejects_invalid_market_time_and_values() -> None:
    valid = uncertainty()
    with pytest.raises(ValuationError, match="market identity"):
        replace(valid, market="not-a-market")  # type: ignore[arg-type]
    with pytest.raises(ValuationError, match="timezone-aware"):
        replace(valid, evaluated_at=datetime(2026, 9, 29, 20))
    with pytest.raises(ValuationError, match="finite Decimals"):
        replace(valid, value=Decimal("NaN"))
    with pytest.raises(ValuationError, match=r"in \[0, 1\]"):
        replace(valid, mapping_penalty=Decimal("1.1"))


def test_uncertainty_is_capped_and_reflects_source_disagreement_and_age() -> None:
    delayed = blend_reference_quotes(
        (
            quote(Venue.KALSHI, 700_000, 10_000),
            quote(Venue.POLYMARKET, 300_000, 10_000, age_ms=4_000),
        ),
        now=NOW,
        config=REF_CONFIG,
    )
    result = estimate_uncertainty(
        delayed, now=NOW, mapping_penalty=Decimal("0.8"), config=UNCERTAINTY_CONFIG
    )
    assert result.source_disagreement == Decimal("0.4")
    assert result.staleness_penalty == Decimal("0.8")
    assert result.value == Decimal("0.5")


def test_executable_edges_use_yes_and_no_complements_with_costs_and_uncertainty() -> None:
    target = quote(Venue.SUSQ, 375_000, 25_000)
    result = evaluate_executable_edges(
        reference_value(),
        target,
        uncertainty(),
        now=NOW,
        config=EDGE_CONFIG,
        mapping_approved=True,
    )
    assert result.yes is not None and result.no is not None
    assert result.yes.side == ContractSide.YES
    assert result.yes.fair_probability == Decimal("0.6")
    assert result.yes.executable_price == Decimal("0.400000")
    assert result.yes.uncertainty_charge == Decimal("0.06")
    assert result.yes.net_edge == Decimal("0.13")
    assert result.yes.exceeds_threshold
    assert result.no.side == ContractSide.NO
    assert result.no.fair_probability == Decimal("0.4")
    assert result.no.executable_price == Decimal("0.650000")
    assert result.no.net_edge == Decimal("-0.32")
    assert not result.no.exceeds_threshold


@pytest.mark.parametrize(
    "target",
    [
        quote(Venue.SUSQ, 375_000, 25_000, age_ms=5_001),
        quote(Venue.SUSQ, 375_000, 25_000, status=SourceStatus.DEGRADED),
    ],
)
def test_edge_rejects_stale_or_degraded_target(target: MarketDataQuote) -> None:
    with pytest.raises(ValuationError, match=r"healthy|stale"):
        evaluate_executable_edges(
            reference_value(),
            target,
            uncertainty(),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )


def test_edge_rejects_mapping_mismatch_and_locked_book() -> None:
    target = quote(Venue.SUSQ, 375_000, 25_000)
    other_market = replace(
        target,
        market=MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "03", Party.DEMOCRATIC),
    )
    with pytest.raises(ValuationError, match="canonical market"):
        evaluate_executable_edges(
            reference_value(),
            other_market,
            uncertainty(),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )
    locked = replace(target, best_ask=target.best_bid)
    with pytest.raises(ValuationError, match="locked or crossed"):
        evaluate_executable_edges(
            reference_value(),
            locked,
            uncertainty(),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )


def test_edge_rejects_uncertainty_for_another_time_or_market() -> None:
    target = quote(Venue.SUSQ, 375_000, 25_000)
    with pytest.raises(ValuationError, match="same time"):
        evaluate_executable_edges(
            reference_value(),
            target,
            replace(uncertainty(), evaluated_at=NOW - timedelta(milliseconds=1)),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )


def test_edge_configuration_and_inputs_fail_closed() -> None:
    with pytest.raises(ValuationError, match="age bound"):
        replace(EDGE_CONFIG, maximum_age_ms=0)
    with pytest.raises(ValuationError, match="finite Decimals"):
        replace(EDGE_CONFIG, per_contract_cost=Decimal("NaN"))
    with pytest.raises(ValuationError, match="nonnegative"):
        replace(EDGE_CONFIG, uncertainty_aversion=Decimal("-1"))
    with pytest.raises(ValuationError, match="Minimum edge"):
        replace(EDGE_CONFIG, minimum_edge=Decimal("1.1"))
    with pytest.raises(ValuationError, match="precision"):
        replace(EDGE_CONFIG, decimal_precision=10)

    reference = reference_value()
    target = quote(Venue.SUSQ, 375_000, 25_000)
    bad_config = cast(EdgeConfig, None)
    bad_target = cast(MarketDataQuote, None)
    bad_approval = cast(bool, None)
    with pytest.raises(ValuationError, match="typed edge"):
        evaluate_executable_edges(
            reference, target, uncertainty(), now=NOW, config=bad_config, mapping_approved=True
        )
    with pytest.raises(ValuationError, match="typed market-data"):
        evaluate_executable_edges(
            reference,
            bad_target,
            uncertainty(),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )
    with pytest.raises(ValuationError, match="unavailable"):
        evaluate_executable_edges(
            replace(reference, fair_probability=None),
            target,
            uncertainty(),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )
    with pytest.raises(ValuationError, match="Susquehanna"):
        evaluate_executable_edges(
            reference,
            quote(Venue.KALSHI, 375_000, 25_000),
            uncertainty(),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )
    with pytest.raises(ValuationError, match="explicit boolean"):
        evaluate_executable_edges(
            reference,
            target,
            uncertainty(),
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=bad_approval,
        )
    one_sided = replace(target, best_bid=None, bid_size=Decimal(0))
    result = evaluate_executable_edges(
        reference, one_sided, uncertainty(), now=NOW, config=EDGE_CONFIG, mapping_approved=True
    )
    assert result.yes is not None and result.no is None
    other_market = replace(
        uncertainty(),
        market=MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "03", Party.DEMOCRATIC),
    )
    with pytest.raises(ValuationError, match="different canonical market"):
        evaluate_executable_edges(
            reference_value(),
            target,
            other_market,
            now=NOW,
            config=EDGE_CONFIG,
            mapping_approved=True,
        )


def test_edge_is_suppressed_without_mapping_approval() -> None:
    result = evaluate_executable_edges(
        reference_value(),
        quote(Venue.SUSQ, 375_000, 25_000),
        uncertainty(Decimal("1")),
        now=NOW,
        config=EDGE_CONFIG,
        mapping_approved=False,
    )
    assert result.yes is None and result.no is None
    assert result.exclusion == EdgeExclusion.MAPPING_NOT_APPROVED


@given(st.integers(min_value=0, max_value=1_000_000))
def test_complement_is_involutive_and_bounded(price_ticks: int) -> None:
    probability = Decimal(price_ticks) / Decimal(1_000_000)
    complement = complement_probability(probability)
    assert Decimal(0) <= complement <= Decimal(1)
    assert complement_probability(complement) == probability


def test_complement_ignores_ambient_decimal_precision() -> None:
    with localcontext() as context:
        context.prec = 2
        assert complement_probability(Decimal("0.123456")) == Decimal("0.876544")


def test_complete_set_scanner_accounts_for_both_legs_costs_and_strict_threshold() -> None:
    profitable = assess_complete_set(
        Decimal("0.45"),
        Decimal("0.48"),
        yes_cost=Decimal("0.01"),
        no_cost=Decimal("0.01"),
        minimum_profit=Decimal("0.02"),
        decimal_precision=50,
    )
    assert profitable.total_cost == Decimal("0.95")
    assert profitable.guaranteed_profit == Decimal("0.05")
    assert profitable.exceeds_threshold

    no_edge = assess_complete_set(
        Decimal("0.5"),
        Decimal("0.48"),
        yes_cost=Decimal("0.01"),
        no_cost=Decimal("0.01"),
        minimum_profit=Decimal(0),
        decimal_precision=50,
    )
    assert no_edge.guaranteed_profit == 0
    assert not no_edge.exceeds_threshold


def test_complete_set_rejects_invalid_inputs_and_precision() -> None:
    with pytest.raises(ValuationError, match="prices"):
        assess_complete_set(
            Decimal("NaN"),
            Decimal("0.4"),
            yes_cost=Decimal(0),
            no_cost=Decimal(0),
            minimum_profit=Decimal(0),
            decimal_precision=50,
        )
    with pytest.raises(ValuationError, match="precision"):
        assess_complete_set(
            Decimal("0.4"),
            Decimal("0.4"),
            yes_cost=Decimal(0),
            no_cost=Decimal(0),
            minimum_profit=Decimal(0),
            decimal_precision=10,
        )
