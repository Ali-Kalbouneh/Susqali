from dataclasses import replace
from decimal import Context, Decimal, localcontext

import pytest

from susqali.domain.values import Identifier, Price, Quantity
from susqali.research.attribution import (
    AttributionError,
    TradeAttribution,
    calibration_buckets,
    summarize_attribution,
)
from susqali.risk.portfolio import ContractSide


def test_fill_markout_adverse_selection_and_outcome_scores() -> None:
    records = (
        TradeAttribution(
            Identifier("strategy:a"),
            "reference-edge",
            "v1",
            ContractSide.YES,
            Quantity(4),
            Quantity(2),
            Decimal("0.10"),
            Decimal("0.20"),
            Price.from_string("0.50"),
            Price.from_string("0.55"),
            Decimal("0.80"),
            True,
        ),
        TradeAttribution(
            Identifier("strategy:a"),
            "reference-edge",
            "v1",
            ContractSide.NO,
            Quantity(2),
            Quantity(2),
            Decimal("0.20"),
            Decimal("-0.10"),
            Price.from_string("0.60"),
            Price.from_string("0.65"),
            Decimal("0.25"),
            False,
        ),
    )

    (summary,) = summarize_attribution(records)

    assert summary.observations == 2
    assert summary.requested_shares == 6
    assert summary.filled_shares == 4
    with localcontext(Context(prec=200)):
        assert summary.fill_rate == Decimal(4) / Decimal(6)
    with localcontext(Context(prec=3)):
        assert summarize_attribution(records) == (summary,)
    assert summary.mean_expected_edge_per_share == Decimal("0.15")
    assert summary.realized_pnl == Decimal("0.10")
    assert summary.mean_signed_markout == Decimal("0")
    assert summary.adverse_selection_rate == Decimal("0.5")
    assert summary.brier_score == Decimal("0.05125")
    assert summary.log_loss is not None and Decimal("0.25") < summary.log_loss < Decimal("0.26")


def test_unfilled_prediction_is_scored_without_inventing_execution() -> None:
    record = TradeAttribution(
        Identifier("strategy:a"),
        "reference-edge",
        "v2",
        ContractSide.YES,
        Quantity(3),
        Quantity(0),
        Decimal("0.04"),
        Decimal("0"),
        None,
        None,
        Decimal("0.7"),
        True,
    )

    (summary,) = summarize_attribution((record,))

    assert summary.fill_rate == Decimal(0)
    assert summary.mean_expected_edge_per_share == Decimal(0)
    assert summary.marked_trades == 0
    assert summary.brier_score == Decimal("0.09")
    assert summary.log_loss is not None


def test_detector_versions_are_separate_and_input_must_be_tuple() -> None:
    record = TradeAttribution(
        Identifier("strategy:a"),
        "detector",
        "v1",
        ContractSide.NO,
        Quantity(1),
        Quantity(0),
        Decimal("0"),
        Decimal("0"),
        None,
        None,
        Decimal("0.5"),
        None,
    )
    assert [row.detector_version for row in summarize_attribution((record,))] == ["v1"]
    with pytest.raises(AttributionError, match="immutable tuple"):
        summarize_attribution([record])  # type: ignore[arg-type]


def prediction() -> TradeAttribution:
    return TradeAttribution(
        Identifier("strategy:a"),
        "detector",
        "v1",
        ContractSide.YES,
        Quantity(1),
        Quantity(0),
        Decimal(0),
        Decimal(0),
        None,
        None,
        Decimal("0.5"),
        None,
    )


def test_calibration_excludes_unsettled_and_keeps_endpoint_probabilities() -> None:
    base = prediction()
    records = (
        base,
        replace(base, probability_yes=Decimal(0), outcome_yes=False),
        replace(base, probability_yes=Decimal(1), outcome_yes=True),
        replace(base, probability_yes=Decimal("0.95"), outcome_yes=False),
    )
    buckets = calibration_buckets(records)
    assert buckets[0].lower == 0 and buckets[0].observations == 1
    assert buckets[-1].upper == 1 and buckets[-1].observations == 2
    assert buckets[-1].mean_probability == Decimal("0.975")
    assert buckets[-1].outcome_frequency == Decimal("0.5")
    assert calibration_buckets((base,)) == ()
    assert summarize_attribution(()) == ()
    assert summarize_attribution((base,))[0].brier_score is None
    with localcontext(Context(prec=3)):
        assert calibration_buckets(records) == buckets
    opposite = replace(base, probability_yes=Decimal(1), outcome_yes=False)
    score = summarize_attribution((opposite,))[0].log_loss
    assert score is not None and Decimal(27) < score < Decimal(28)


@pytest.mark.parametrize(
    "field,value",
    [
        ("strategy_id", "bad"),
        ("detector_name", ""),
        ("detector_version", ""),
        ("side", "yes"),
        ("requested_quantity", Quantity(0)),
        ("filled_quantity", Quantity(2)),
        ("expected_edge_per_share", Decimal("NaN")),
        ("realized_pnl", Decimal("1e19")),
        ("realized_pnl", Decimal(1)),
        ("probability_yes", Decimal(-1)),
        ("probability_yes", Decimal("1e-19")),
        ("outcome_yes", 1),
        ("execution_price", Price(1)),
        ("markout_price", Price(1)),
    ],
)
def test_attribution_rejects_invalid_evidence(field: str, value: object) -> None:
    with pytest.raises(AttributionError):
        replace(prediction(), **{field: value})  # type: ignore[arg-type]


@pytest.mark.parametrize("bucket_count", [0, 101, True])
def test_invalid_calibration_bucket_counts(bucket_count: int) -> None:
    with pytest.raises(AttributionError):
        calibration_buckets((), bucket_count=bucket_count)
