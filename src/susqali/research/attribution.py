"""Deterministic trade attribution and probabilistic score summaries."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, localcontext

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.values import Identifier, Price, Quantity
from susqali.risk.portfolio import ContractSide

_ZERO = Decimal(0)
_ONE = Decimal(1)
_LOG_EPSILON = Decimal("0.000000000001")


class AttributionError(ValueError):
    """Invalid attribution evidence or inconsistent aggregation input."""


@dataclass(frozen=True, slots=True)
class TradeAttribution:
    """Prices are canonical YES prices, including for NO trade markout inputs."""

    strategy_id: Identifier
    detector_name: str
    detector_version: str
    side: ContractSide
    requested_quantity: Quantity
    filled_quantity: Quantity
    expected_edge_per_share: Decimal
    realized_pnl: Decimal
    execution_price: Price | None
    markout_price: Price | None
    probability_yes: Decimal
    outcome_yes: bool | None

    def __post_init__(self) -> None:
        if not isinstance(self.strategy_id, Identifier):
            raise AttributionError("Strategy identity must be validated")
        if (
            not isinstance(self.detector_name, str)
            or not self.detector_name
            or not isinstance(self.detector_version, str)
            or not self.detector_version
        ):
            raise AttributionError("Detector identity and version are required")
        if not isinstance(self.side, ContractSide):
            raise AttributionError("Trade side must be explicit")
        if (
            not isinstance(self.requested_quantity, Quantity)
            or self.requested_quantity.units == 0
            or not isinstance(self.filled_quantity, Quantity)
            or self.filled_quantity.units > self.requested_quantity.units
        ):
            raise AttributionError("Filled quantity must not exceed positive requested quantity")
        for value in (self.expected_edge_per_share, self.realized_pnl):
            if not _bounded(value):
                raise AttributionError("Financial attribution values must be finite Decimals")
        if not _bounded(self.probability_yes) or not _ZERO <= self.probability_yes <= _ONE:
            raise AttributionError("Outcome probability must be within [0, 1]")
        if self.outcome_yes is not None and type(self.outcome_yes) is not bool:
            raise AttributionError("Outcome must be yes, no, or unsettled")
        if self.filled_quantity.units == 0:
            if self.realized_pnl != 0:
                raise AttributionError("Unfilled order cannot realize trading P&L")
            if self.execution_price is not None or self.markout_price is not None:
                raise AttributionError("Unfilled order cannot have execution or markout prices")
        elif not isinstance(self.execution_price, Price):
            raise AttributionError("Filled trade requires an execution price")
        if self.markout_price is not None and not isinstance(self.markout_price, Price):
            raise AttributionError("Markout price must be canonical")


@dataclass(frozen=True, slots=True)
class DetectorAttribution:
    strategy_id: Identifier
    detector_name: str
    detector_version: str
    observations: int
    requested_shares: int
    filled_shares: int
    fill_rate: Decimal
    mean_expected_edge_per_share: Decimal
    realized_pnl: Decimal
    marked_trades: int
    mean_signed_markout: Decimal
    adverse_selection_rate: Decimal
    scored_outcomes: int
    brier_score: Decimal | None
    log_loss: Decimal | None


def _mean(total: Decimal, count: int) -> Decimal:
    return total / Decimal(count) if count else _ZERO


def _log_loss(probability: Decimal, outcome_yes: bool) -> Decimal:
    clipped = min(_ONE - _LOG_EPSILON, max(_LOG_EPSILON, probability))
    return -(clipped.ln() if outcome_yes else (_ONE - clipped).ln())


@decimal_calculation
def summarize_attribution(records: tuple[TradeAttribution, ...]) -> tuple[DetectorAttribution, ...]:
    """Aggregate fill quality and outcome scores by immutable strategy/detector version."""
    if type(records) is not tuple or any(
        not isinstance(item, TradeAttribution) for item in records
    ):
        raise AttributionError("Attribution input must be an immutable tuple of validated records")
    groups: dict[tuple[Identifier, str, str], list[TradeAttribution]] = {}
    for record in records:
        key = (record.strategy_id, record.detector_name, record.detector_version)
        groups.setdefault(key, []).append(record)

    results: list[DetectorAttribution] = []
    for (strategy, detector, version), items in sorted(
        groups.items(), key=lambda item: (item[0][0].value, item[0][1], item[0][2])
    ):
        requested = sum(item.requested_quantity.units for item in items)
        filled = sum(item.filled_quantity.units for item in items)
        expected_edge = sum(
            (item.expected_edge_per_share * Decimal(item.filled_quantity.units) for item in items),
            _ZERO,
        )
        marked = [
            item for item in items if item.filled_quantity.units and item.markout_price is not None
        ]
        scores = [item for item in items if item.outcome_yes is not None]
        with localcontext(Context(prec=50)):
            signed_markouts = [
                (item.markout_price.ticks - item.execution_price.ticks)
                * (1 if item.side is ContractSide.YES else -1)
                * item.filled_quantity.units
                for item in marked
                if item.markout_price is not None and item.execution_price is not None
            ]
            mean_markout_ticks = (
                Decimal(sum(signed_markouts))
                / Decimal(sum(item.filled_quantity.units for item in marked))
                if marked
                else _ZERO
            )
            brier_total = sum(
                (
                    (item.probability_yes - Decimal(item.outcome_yes is True)) ** 2
                    for item in scores
                ),
                _ZERO,
            )
            log_total = sum(
                (_log_loss(item.probability_yes, item.outcome_yes is True) for item in scores),
                _ZERO,
            )
            brier = _mean(brier_total, len(scores)) if scores else None
            log_loss = _mean(log_total, len(scores)) if scores else None
        results.append(
            DetectorAttribution(
                strategy,
                detector,
                version,
                len(items),
                requested,
                filled,
                Decimal(filled) / Decimal(requested),
                _mean(expected_edge, filled),
                sum((item.realized_pnl for item in items), _ZERO),
                len(marked),
                mean_markout_ticks / Decimal(1_000_000),
                Decimal(
                    sum(
                        item.filled_quantity.units
                        for item, signed in zip(marked, signed_markouts, strict=True)
                        if signed < 0
                    )
                )
                / Decimal(sum(item.filled_quantity.units for item in marked))
                if marked
                else _ZERO,
                len(scores),
                brier,
                log_loss,
            )
        )
    return tuple(results)


def _bounded(value: Decimal) -> bool:
    if not isinstance(value, Decimal) or not value.is_finite():
        return False
    parts = value.as_tuple()
    return (
        len(parts.digits) <= 36
        and isinstance(parts.exponent, int)
        and -18 <= parts.exponent <= 18
        and value.adjusted() <= 18
    )


@dataclass(frozen=True, slots=True)
class CalibrationBucket:
    lower: Decimal
    upper: Decimal
    observations: int
    mean_probability: Decimal
    outcome_frequency: Decimal


@decimal_calculation
def calibration_buckets(
    records: tuple[TradeAttribution, ...], *, bucket_count: int = 10
) -> tuple[CalibrationBucket, ...]:
    """Equal-width probability buckets, with p=1 in the final bucket.

    Predictions are per supplied observation, not independent outcome samples.
    Unsettled outcomes are excluded. This does not fit or promote a calibrator.
    """
    if type(bucket_count) is not int or not 1 <= bucket_count <= 100:
        raise AttributionError("Calibration bucket count must be within [1, 100]")
    if type(records) is not tuple or any(
        not isinstance(item, TradeAttribution) for item in records
    ):
        raise AttributionError("Calibration requires immutable validated records")
    grouped: dict[int, list[TradeAttribution]] = {}
    for record in records:
        if record.outcome_yes is not None:
            index = min(bucket_count - 1, int(record.probability_yes * bucket_count))
            grouped.setdefault(index, []).append(record)
    return tuple(
        CalibrationBucket(
            Decimal(index) / bucket_count,
            Decimal(index + 1) / bucket_count,
            len(items),
            sum((item.probability_yes for item in items), _ZERO) / len(items),
            Decimal(sum(item.outcome_yes is True for item in items)) / len(items),
        )
        for index, items in sorted(grouped.items())
    )
