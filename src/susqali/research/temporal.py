"""Receipt-time aligned lead/lag research with purged train/evaluation boundaries."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.values import Identifier, MarketKey, Price, Venue, utc
from susqali.research.attribution import _bounded


class TemporalResearchError(ValueError):
    """Invalid historical evidence or a leaking research partition."""


@dataclass(frozen=True, slots=True)
class PriceSample:
    sample_id: Identifier
    market: MarketKey
    venue: Venue
    observed_at: datetime
    price_yes: Price

    def __post_init__(self) -> None:
        if (
            not isinstance(self.sample_id, Identifier)
            or not isinstance(self.market, MarketKey)
            or not isinstance(self.venue, Venue)
            or not isinstance(self.price_yes, Price)
        ):
            raise TemporalResearchError("Price samples require canonical identity and price")
        object.__setattr__(self, "observed_at", utc(self.observed_at))


@dataclass(frozen=True, slots=True)
class LagPair:
    pair_id: Identifier
    market: MarketKey
    feature_at: datetime
    label_start: datetime
    label_end: datetime
    source_change: Decimal
    target_change: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.pair_id, Identifier) or not isinstance(self.market, MarketKey):
            raise TemporalResearchError("Lag pairs require canonical identity")
        for name in ("feature_at", "label_start", "label_end"):
            object.__setattr__(self, name, utc(getattr(self, name)))
        if not self.feature_at <= self.label_start < self.label_end:
            raise TemporalResearchError("Target return window cannot precede feature availability")
        if any(
            not _bounded(value) or not -1 <= value <= 1
            for value in (self.source_change, self.target_change)
        ):
            raise TemporalResearchError("Probability changes must be bounded Decimals in [-1, 1]")


@decimal_calculation
def build_lag_pairs(
    samples: tuple[PriceSample, ...],
    *,
    source: Venue,
    target: Venue,
    interval_ms: int,
    lag_ms: int,
) -> tuple[LagPair, ...]:
    """Exact receipt-time grid only: gaps are omitted, never filled with future prices.

    Price samples must already be health/freshness-validated public observations.
    No interpolation, economic equivalence assertion, or causal inference occurs.
    Lag must be at least one interval so source and target windows do not overlap.
    """
    if (
        type(samples) is not tuple
        or len(samples) > 10000
        or any(not isinstance(item, PriceSample) for item in samples)
    ):
        raise TemporalResearchError("Samples must be bounded immutable evidence")
    if not isinstance(source, Venue) or not isinstance(target, Venue) or source is target:
        raise TemporalResearchError("Distinct typed source and target venues are required")
    if (
        type(interval_ms) is not int
        or type(lag_ms) is not int
        or not 0 < interval_ms <= lag_ms <= 3600000
    ):
        raise TemporalResearchError(
            "Intervals and lag must be bounded positive integer milliseconds"
        )
    index: dict[tuple[MarketKey, Venue, datetime], PriceSample] = {}
    ids: dict[Identifier, PriceSample] = {}
    for sample in samples:
        key = (sample.market, sample.venue, sample.observed_at)
        if (sample.sample_id in ids and ids[sample.sample_id] != sample) or (
            key in index and index[key] != sample
        ):
            raise TemporalResearchError("Conflicting sample identity or receipt-time price")
        ids[sample.sample_id] = sample
        index[key] = sample
    interval = timedelta(milliseconds=interval_ms)
    lag = timedelta(milliseconds=lag_ms)
    pairs: list[LagPair] = []
    for sample in sorted(
        index.values(),
        key=lambda item: (item.observed_at, item.market.stable_key(), item.sample_id.value),
    ):
        if sample.venue is not source:
            continue
        previous = index.get((sample.market, source, sample.observed_at - interval))
        later = index.get((sample.market, target, sample.observed_at + lag))
        target_previous = index.get((sample.market, target, sample.observed_at + lag - interval))
        if previous is None or later is None or target_previous is None:
            continue
        identity = json.dumps(
            [item.sample_id.value for item in (previous, sample, target_previous, later)],
            separators=(",", ":"),
        )
        pairs.append(
            LagPair(
                Identifier("lag:" + sha256(identity.encode()).hexdigest()),
                sample.market,
                sample.observed_at,
                target_previous.observed_at,
                later.observed_at,
                Decimal(sample.price_yes.ticks - previous.price_yes.ticks) / Decimal(1000000),
                Decimal(later.price_yes.ticks - target_previous.price_yes.ticks) / Decimal(1000000),
            )
        )
    return tuple(pairs)


@dataclass(frozen=True, slots=True)
class CorrelationEstimate:
    samples: int
    markets: int
    coefficient: Decimal | None
    warnings: tuple[str, ...]


@decimal_calculation
def estimate_correlation(
    pairs: tuple[LagPair, ...], *, minimum_samples: int = 30
) -> CorrelationEstimate:
    if (
        type(pairs) is not tuple
        or len(pairs) > 10000
        or any(not isinstance(item, LagPair) for item in pairs)
    ):
        raise TemporalResearchError("Correlation requires bounded immutable pairs")
    if type(minimum_samples) is not int or not 2 <= minimum_samples <= 10000:
        raise TemporalResearchError("Minimum sample policy must be within [2, 10000]")
    unique: dict[Identifier, LagPair] = {}
    for pair in pairs:
        if pair.pair_id in unique and unique[pair.pair_id] != pair:
            raise TemporalResearchError("Conflicting lag pair identity")
        unique[pair.pair_id] = pair
    items = sorted(unique.values(), key=lambda item: (item.feature_at, item.pair_id.value))
    warnings = ["correlation_is_not_causation", "independence_and_confidence_interval_unverified"]
    if len(items) < minimum_samples:
        warnings.append("insufficient_sample")
    windows: dict[MarketKey, datetime] = {}
    for item in sorted(items, key=lambda item: (item.label_start, item.pair_id.value)):
        if (
            item.market in windows
            and item.label_start < windows[item.market]
            and "overlapping_target_windows" not in warnings
        ):
            warnings.append("overlapping_target_windows")
        windows[item.market] = max(windows.get(item.market, item.label_end), item.label_end)
    coefficient = None
    if len(items) >= 2:
        mean_x = sum((item.source_change for item in items), Decimal(0)) / len(items)
        mean_y = sum((item.target_change for item in items), Decimal(0)) / len(items)
        cross = sum(
            ((item.source_change - mean_x) * (item.target_change - mean_y) for item in items),
            Decimal(0),
        )
        variance_x = sum(((item.source_change - mean_x) ** 2 for item in items), Decimal(0))
        variance_y = sum(((item.target_change - mean_y) ** 2 for item in items), Decimal(0))
        if variance_x and variance_y:
            coefficient = max(
                Decimal(-1), min(Decimal(1), cross / (variance_x * variance_y).sqrt())
            )
        else:
            warnings.append("constant_series")
    return CorrelationEstimate(
        len(items), len({item.market for item in items}), coefficient, tuple(warnings)
    )


@dataclass(frozen=True, slots=True)
class TimeSplitReport:
    split_at: datetime
    evaluation_end: datetime
    embargo_ms: int
    training: CorrelationEstimate
    evaluation: CorrelationEstimate
    purged_pairs: int
    sign_persisted: bool | None
    promotion_available: bool = False


@decimal_calculation
def evaluate_time_split(
    pairs: tuple[LagPair, ...],
    *,
    split_at: datetime,
    evaluation_end: datetime,
    embargo_ms: int = 0,
    minimum_samples: int = 30,
) -> TimeSplitReport:
    """Purge training labels touching the split, and evaluation features in embargo."""
    # Validate and deduplicate before partitioning, including excluded evidence.
    estimate_correlation(pairs, minimum_samples=minimum_samples)
    unique = {item.pair_id: item for item in pairs}
    split_at, evaluation_end = utc(split_at), utc(evaluation_end)
    if type(embargo_ms) is not int or not 0 <= embargo_ms <= 86400000:
        raise TemporalResearchError("Embargo must be bounded integer milliseconds")
    evaluation_start = split_at + timedelta(milliseconds=embargo_ms)
    if evaluation_end <= evaluation_start:
        raise TemporalResearchError("Evaluation interval must follow the split and embargo")
    training = tuple(item for item in unique.values() if item.label_end < split_at)
    evaluation = tuple(
        item
        for item in unique.values()
        if item.feature_at >= evaluation_start and item.label_end < evaluation_end
    )
    train_report = estimate_correlation(training, minimum_samples=minimum_samples)
    test_report = estimate_correlation(evaluation, minimum_samples=minimum_samples)
    train_r, test_r = train_report.coefficient, test_report.coefficient
    sign = (train_r * test_r > 0) if train_r is not None and test_r is not None else None
    return TimeSplitReport(
        split_at,
        evaluation_end,
        embargo_ms,
        train_report,
        test_report,
        len(unique) - len(training) - len(evaluation),
        sign,
    )
