from dataclasses import replace
from datetime import timedelta
from decimal import Context, Decimal, localcontext

import pytest

from susqali.domain.values import Identifier, Price, Venue
from susqali.research.temporal import (
    LagPair,
    PriceSample,
    TemporalResearchError,
    build_lag_pairs,
    estimate_correlation,
    evaluate_time_split,
)
from tests.replay.test_bot_recording import policy


def samples() -> tuple[PriceSample, ...]:
    request = policy()
    prices = [400000]
    for change in (10000, 20000, -10000, -20000) * 4:
        prices.append(prices[-1] + change)
    return tuple(
        PriceSample(
            Identifier(f"sample:{venue.value}:{index}"),
            request.market,
            venue,
            request.evaluated_at + timedelta(seconds=index),
            Price(value),
        )
        for venue in (Venue.KALSHI, Venue.SUSQ)
        for index, value in enumerate(
            prices if venue is Venue.KALSHI else [prices[0], *prices[:-1]]
        )
    )


def pairs() -> tuple[LagPair, ...]:
    return build_lag_pairs(
        samples(), source=Venue.KALSHI, target=Venue.SUSQ, interval_ms=1000, lag_ms=1000
    )


def test_leadlag_exact_alignment_and_purged_time_split() -> None:
    aligned = pairs()
    assert len(aligned) == 15
    estimate = estimate_correlation(aligned, minimum_samples=2)
    assert estimate.coefficient == 1
    assert estimate.markets == 1
    assert "correlation_is_not_causation" in estimate.warnings
    at = policy().evaluated_at
    report = evaluate_time_split(
        aligned,
        split_at=at + timedelta(seconds=8),
        evaluation_end=at + timedelta(seconds=17),
        embargo_ms=1000,
        minimum_samples=2,
    )
    assert report.training.samples == 6
    assert report.evaluation.samples == 7
    assert report.purged_pairs == 2
    assert report.sign_persisted is True
    assert report.promotion_available is False
    assert (
        build_lag_pairs(
            tuple(reversed(samples())),
            source=Venue.KALSHI,
            target=Venue.SUSQ,
            interval_ms=1000,
            lag_ms=1000,
        )
        == aligned
    )
    with localcontext(Context(prec=3)):
        assert (
            build_lag_pairs(
                samples(), source=Venue.KALSHI, target=Venue.SUSQ, interval_ms=1000, lag_ms=1000
            )
            == aligned
        )
        assert estimate_correlation(aligned, minimum_samples=2) == estimate


def test_missing_grid_points_are_not_filled_and_duplicate_samples_are_idempotent() -> None:
    observed = samples()
    trimmed = tuple(item for item in observed if item.sample_id.value != "sample:susq:5")
    assert (
        len(
            build_lag_pairs(
                trimmed, source=Venue.KALSHI, target=Venue.SUSQ, interval_ms=1000, lag_ms=1000
            )
        )
        == 13
    )
    assert (
        build_lag_pairs(
            (*observed, observed[0]),
            source=Venue.KALSHI,
            target=Venue.SUSQ,
            interval_ms=1000,
            lag_ms=1000,
        )
        == pairs()
    )
    with pytest.raises(TemporalResearchError, match="Conflicting"):
        build_lag_pairs(
            (*observed, replace(observed[0], price_yes=Price(1))),
            source=Venue.KALSHI,
            target=Venue.SUSQ,
            interval_ms=1000,
            lag_ms=1000,
        )
    with pytest.raises(TemporalResearchError, match="Conflicting"):
        build_lag_pairs(
            (*observed, replace(observed[0], sample_id=Identifier("different"))),
            source=Venue.KALSHI,
            target=Venue.SUSQ,
            interval_ms=1000,
            lag_ms=1000,
        )


def test_constant_reversed_small_sample_and_overlap_warnings() -> None:
    observed = pairs()
    constant = tuple(replace(pair, target_change=Decimal("0.1")) for pair in observed)
    assert estimate_correlation(constant).coefficient is None
    assert "constant_series" in estimate_correlation(constant).warnings
    assert "insufficient_sample" in estimate_correlation(observed).warnings
    reversed_series = tuple(replace(pair, target_change=-pair.target_change) for pair in observed)
    assert estimate_correlation(reversed_series, minimum_samples=2).coefficient == -1
    overlapping = replace(
        observed[0],
        pair_id=Identifier("overlap"),
        label_end=observed[0].label_end + timedelta(seconds=2),
    )
    assert "overlapping_target_windows" in estimate_correlation((*observed, overlapping)).warnings
    assert estimate_correlation((*observed, observed[0])) == estimate_correlation(observed)
    assert estimate_correlation(()).coefficient is None
    with pytest.raises(TemporalResearchError, match="Conflicting"):
        estimate_correlation((*observed, replace(observed[0], source_change=Decimal("0.7"))))


def test_split_never_uses_boundary_crossing_training_labels() -> None:
    observed = pairs()
    at = policy().evaluated_at
    crossing = replace(observed[0], label_end=at + timedelta(seconds=10))
    report = evaluate_time_split(
        (crossing,), split_at=at + timedelta(seconds=5), evaluation_end=at + timedelta(seconds=11)
    )
    assert report.training.samples == 0 and report.evaluation.samples == 0
    assert report.purged_pairs == 1 and report.sign_persisted is None
    with pytest.raises(TemporalResearchError, match="Evaluation"):
        evaluate_time_split(observed, split_at=at, evaluation_end=at)
    with pytest.raises(TemporalResearchError, match="Embargo"):
        evaluate_time_split(
            observed, split_at=at, evaluation_end=at + timedelta(seconds=100), embargo_ms=-1
        )


@pytest.mark.parametrize("interval,lag", [(0, 1), (1000, 999), (1, 3600001), (True, 1000)])
def test_invalid_interval_or_lag(interval: int, lag: int) -> None:
    with pytest.raises(TemporalResearchError):
        build_lag_pairs(
            samples(), source=Venue.KALSHI, target=Venue.SUSQ, interval_ms=interval, lag_ms=lag
        )


@pytest.mark.parametrize("minimum", [1, True, 10001])
def test_invalid_sample_policy(minimum: int) -> None:
    with pytest.raises(TemporalResearchError):
        estimate_correlation((), minimum_samples=minimum)


@pytest.mark.parametrize(
    "field,value",
    [
        ("pair_id", "bad"),
        ("market", "bad"),
        ("source_change", Decimal("NaN")),
        ("target_change", Decimal(2)),
    ],
)
def test_invalid_pair_evidence(field: str, value: object) -> None:
    with pytest.raises(TemporalResearchError):
        replace(pairs()[0], **{field: value})  # type: ignore[arg-type]


def test_invalid_record_and_collection_types() -> None:
    with pytest.raises(TemporalResearchError):
        replace(samples()[0], price_yes="bad")  # type: ignore[arg-type]
    with pytest.raises(TemporalResearchError):
        replace(pairs()[0], label_start=pairs()[0].feature_at - timedelta(seconds=1))
    with pytest.raises(TemporalResearchError):
        build_lag_pairs([], source=Venue.KALSHI, target=Venue.SUSQ, interval_ms=1000, lag_ms=1000)  # type: ignore[arg-type]
    with pytest.raises(TemporalResearchError):
        build_lag_pairs((), source=Venue.SUSQ, target=Venue.SUSQ, interval_ms=1000, lag_ms=1000)
    with pytest.raises(TemporalResearchError):
        estimate_correlation([])  # type: ignore[arg-type]
