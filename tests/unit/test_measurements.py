from dataclasses import replace
from datetime import timedelta
from decimal import Context, Decimal, localcontext

import pytest

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, Price, Quantity, Venue
from susqali.research.attribution import AttributionError
from susqali.research.measurements import (
    ExecutionObservation,
    decompose_pnl,
    measure_markouts,
    summarize_executions,
)
from susqali.risk.portfolio import ContractSide
from susqali.simulation.bot import simulate_bot_step
from susqali.simulation.fills import FillReason, FillStatus
from tests.replay.test_bot_recording import COSTS, policy


def observation() -> ExecutionObservation:
    request = policy()
    result = simulate_bot_step(request, starting_balance=Decimal(100000), costs=COSTS)
    assert result.fill is not None
    quote = next(stream.quote for stream in request.state.streams if stream.key.venue is Venue.SUSQ)
    assert quote is not None
    return ExecutionObservation(
        request.observation_id,
        request.strategy_id,
        Identifier("reference-edge"),
        Identifier("v1"),
        request.market,
        quote.venue_market_id,
        ContractSide.YES,
        request.evaluated_at,
        result.fill,
        Decimal("0.8"),
        COSTS.entry_cost(result.fill.filled_quantity),
        COSTS.settlement_cost(result.fill.filled_quantity),
    )


def later_quote(offset_ms: int = 1000) -> MarketDataQuote:
    request = policy()
    quote = next(stream.quote for stream in request.state.streams if stream.key.venue is Venue.SUSQ)
    assert quote is not None
    at = request.evaluated_at + timedelta(milliseconds=offset_ms)
    return replace(
        quote,
        event_id=Identifier(f"mark:{offset_ms}"),
        best_bid=Price(550000),
        best_ask=Price(600000),
        received_timestamp=at,
        event_timestamp=at,
    )


def test_fill_decomposition_preserves_unsettled_and_reconciles_exact_net_pnl() -> None:
    observed = observation()
    unsettled = decompose_pnl(observed)
    assert unsettled.expected_gross_pnl == Decimal(3)
    assert unsettled.expected_net_pnl == Decimal("2.96")
    assert unsettled.realized_net_pnl is None
    settled = replace(
        observed, outcome_yes=True, settled_at=observed.filled_at + timedelta(seconds=10)
    )
    pnl = decompose_pnl(settled)
    assert pnl.realized_gross_pnl == Decimal(5)
    assert pnl.realized_net_pnl == Decimal("4.96")
    assert pnl.realized_net_edge_per_share == Decimal("0.496")
    assert pnl.outcome_surprise_pnl == Decimal(2)
    with localcontext(Context(prec=3)):
        assert decompose_pnl(settled) == pnl
    no = decompose_pnl(replace(settled, side=ContractSide.NO, outcome_yes=False))
    assert no.expected_gross_pnl == -3
    assert no.realized_net_pnl == Decimal("4.96")
    assert no.outcome_surprise_pnl == 8


def test_executable_markouts_and_no_complement_do_not_use_midpoints() -> None:
    observed = observation()
    quote = later_quote()
    marks = measure_markouts(observed, (quote,), horizons_ms=(5000, 1000))
    assert marks[0].gross_per_share == Decimal("0.05")
    assert marks[0].entry_fee_adjusted_pnl == Decimal("0.47")
    assert marks[1].reason == "evidence_missing"
    (no,) = measure_markouts(replace(observed, side=ContractSide.NO), (quote,), horizons_ms=(1000,))
    assert no.executable_price == Price(400000)
    assert no.gross_per_share == Decimal("-0.1")
    with localcontext(Context(prec=3)):
        assert measure_markouts(observed, (quote,), horizons_ms=(5000, 1000)) == marks


@pytest.mark.parametrize(
    "condition",
    [
        "early",
        "late",
        "stale",
        "future",
        "unhealthy",
        "reference",
        "wrong_stream",
        "settled",
        "empty_bid",
    ],
)
def test_markout_missing_or_wrong_evidence_never_produces_a_price(condition: str) -> None:
    observed = observation()
    quote = later_quote()
    if condition == "early":
        quote = later_quote(999)
    elif condition == "late":
        quote = later_quote(2001)
    elif condition == "stale":
        quote = replace(quote, event_timestamp=quote.received_timestamp - timedelta(seconds=6))
    elif condition == "future":
        quote = replace(quote, event_timestamp=quote.received_timestamp + timedelta(seconds=1))
    elif condition == "unhealthy":
        quote = replace(quote, status=SourceStatus.DEGRADED)
    elif condition == "reference":
        quote = replace(quote, venue=Venue.KALSHI)
    elif condition == "wrong_stream":
        quote = replace(quote, venue_market_id=Identifier("wrong"))
    elif condition == "settled":
        observed = replace(observed, outcome_yes=True, settled_at=quote.received_timestamp)
    else:
        quote = replace(quote, best_bid=None, bid_size=Decimal(0))
    (mark,) = measure_markouts(observed, (quote,), horizons_ms=(1000,))
    assert mark.reason == "evidence_missing" and mark.entry_fee_adjusted_pnl is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("observation_id", "bad"),
        ("venue_market_id", "bad"),
        ("market", "bad"),
        ("side", "yes"),
        ("fill", None),
        ("probability_yes", Decimal("NaN")),
        ("probability_yes", Decimal("1.01")),
        ("entry_fee", Decimal(-1)),
        ("settlement_fee", Decimal("Infinity")),
        ("outcome_yes", 1),
        ("outcome_yes", True),
        ("settled_at", policy().evaluated_at),
    ],
)
def test_execution_evidence_rejects_invalid_fields(field: str, value: object) -> None:
    with pytest.raises(AttributionError):
        replace(observation(), **{field: value})  # type: ignore[arg-type]


@pytest.mark.parametrize("horizons", [(), (0,), (-1,), (True,), (1000, 1000), (604800001,)])
def test_invalid_horizons_are_rejected(horizons: tuple[int, ...]) -> None:
    with pytest.raises(AttributionError, match="horizons"):
        measure_markouts(observation(), (), horizons_ms=horizons)


def test_unfilled_and_unsettled_measurements_do_not_invent_realized_edge() -> None:
    observed = observation()
    missed = replace(
        observed.fill,
        filled_quantity=Quantity(0),
        remaining_quantity=Quantity(10),
        execution_price=None,
        total_cost=Decimal(0),
        status=FillStatus.MISSED,
        reason=FillReason.QUEUE_UNFILLED,
    )
    unfilled = replace(observed, fill=missed, entry_fee=Decimal(0), settlement_fee=Decimal(0))
    assert measure_markouts(unfilled, (later_quote(),), horizons_ms=(1000,))[0].reason == "unfilled"
    assert decompose_pnl(unfilled).expected_net_pnl == 0
    final = replace(unfilled, outcome_yes=True, settled_at=unfilled.filled_at)
    assert decompose_pnl(final).realized_net_edge_per_share is None
    with pytest.raises(AttributionError, match="Unfilled"):
        replace(unfilled, entry_fee=Decimal("0.01"))
    with pytest.raises(AttributionError, match="precede"):
        replace(observed, outcome_yes=True, settled_at=observed.filled_at - timedelta(seconds=1))


def test_markout_depth_duplicates_and_invalid_inputs() -> None:
    observed = observation()
    quote = later_quote()
    assert measure_markouts(observed, (quote, quote), horizons_ms=(1000,)) == measure_markouts(
        observed, (quote,), horizons_ms=(1000,)
    )
    with pytest.raises(AttributionError, match="Conflicting"):
        measure_markouts(observed, (quote, replace(quote, bid_size=Decimal(99))))
    assert (
        measure_markouts(observed, (replace(quote, bid_size=Decimal(9)),), horizons_ms=(1000,))[
            0
        ].reason
        == "evidence_missing"
    )
    assert (
        measure_markouts(
            replace(observed, side=ContractSide.NO),
            (replace(quote, best_ask=None, ask_size=Decimal(0)),),
            horizons_ms=(1000,),
        )[0].reason
        == "evidence_missing"
    )
    with pytest.raises(AttributionError):
        measure_markouts(observed, [quote])  # type: ignore[arg-type]
    with pytest.raises(AttributionError):
        measure_markouts(observed, (), maximum_delay_ms=-1)
    with pytest.raises(AttributionError):
        measure_markouts(observed, (), maximum_age_ms=True)


def test_pipeline_summaries_deduplicate_and_group_detector_versions() -> None:
    observed = observation()
    settled = replace(
        observed, outcome_yes=True, settled_at=observed.filled_at + timedelta(seconds=10)
    )
    open_trade = replace(
        observed,
        observation_id=Identifier("other"),
        detector_version=Identifier("v2"),
        fill=replace(observed.fill, order_id=Identifier("other-order")),
    )
    report = summarize_executions((settled, open_trade, settled))
    assert report.observations == 2 and report.duplicate_deliveries == 1
    assert report.unsettled_observations == 1
    assert report.expected_net_pnl == Decimal("5.92")
    assert report.settled_net_pnl == Decimal("4.96")
    assert [detector.detector_version for detector in report.detectors] == ["v1", "v2"]
    assert report.calibration[0].observations == 1
    assert summarize_executions((open_trade, settled)) == summarize_executions(
        (settled, open_trade)
    )
    with localcontext(Context(prec=3)):
        assert summarize_executions((settled, open_trade, settled)) == report
    with pytest.raises(AttributionError, match="Conflicting"):
        summarize_executions((settled, replace(settled, probability_yes=Decimal("0.7"))))
    with pytest.raises(AttributionError, match="immutable"):
        summarize_executions([settled])  # type: ignore[arg-type]
    assert summarize_executions(()).observations == 0
    with pytest.raises(AttributionError, match="terminal simulated fill"):
        summarize_executions((observed, replace(observed, observation_id=Identifier("redelivery"))))
