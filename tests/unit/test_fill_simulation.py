from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Quantity, Venue
from susqali.risk.portfolio import ContractSide
from susqali.simulation.fills import (
    FillReason,
    FillResult,
    FillSimulationError,
    FillStatus,
    QueueModel,
    RestingTradeEvidence,
    SimulatedOrder,
    simulate_fill,
)
from susqali.strategy.timing import ExecutionStyle

NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)


def quote(
    *,
    bid: str | None = "0.40",
    ask: str | None = "0.45",
    bid_size: str = "10",
    ask_size: str = "10",
    status: SourceStatus = SourceStatus.HEALTHY,
    venue: Venue = Venue.SUSQ,
) -> MarketDataQuote:
    return MarketDataQuote(
        Identifier("susq:event"),
        MARKET,
        venue,
        Identifier("susq:market"),
        Price.from_string(bid) if bid is not None else None,
        Price.from_string(ask) if ask is not None else None,
        Decimal(bid_size),
        Decimal(ask_size),
        NOW,
        NOW,
        status,
        1,
    )


def order(
    *,
    side: ContractSide = ContractSide.YES,
    style: ExecutionStyle = ExecutionStyle.TAKER,
    limit: str = "0.50",
    quantity: int = 5,
) -> SimulatedOrder:
    return SimulatedOrder(
        Identifier("sim:order-1"),
        side,
        style,
        Price.from_string(limit),
        Quantity(quantity),
        MARKET,
        Identifier("susq:market"),
        NOW,
    )


def simulate(
    proposal: SimulatedOrder,
    book: MarketDataQuote | None = None,
    *,
    queue: QueueModel = QueueModel.CONSERVATIVE,
    evidence: RestingTradeEvidence | None = None,
) -> FillResult:
    return simulate_fill(
        proposal,
        book or quote(),
        queue_model=queue,
        now=NOW,
        maximum_age_ms=5_000,
        resting_evidence=evidence,
    )


def resting_evidence(volume: Decimal, queue: Decimal) -> RestingTradeEvidence:
    return RestingTradeEvidence(volume, queue, Identifier("sim:order-1"), NOW)


def test_marketable_yes_fill_is_depth_limited_and_exact_decimal_cost() -> None:
    result = simulate(order(quantity=5), quote(ask_size="2.5"))
    assert result.status is FillStatus.PARTIAL
    assert result.reason is FillReason.MARKETABLE_DEPTH
    assert result.filled_quantity == Quantity(2)
    assert result.remaining_quantity == Quantity(3)
    assert result.execution_price == Price.from_string("0.45")
    assert result.total_cost == Decimal("0.900000")


def test_marketable_no_uses_complementary_yes_bid_and_fractional_depth_is_not_rounded_up() -> None:
    result = simulate(
        order(side=ContractSide.NO, limit="0.55", quantity=3),
        quote(bid="0.45", bid_size="1.9"),
    )
    assert result.status is FillStatus.PARTIAL
    assert result.filled_quantity == Quantity(1)
    assert result.execution_price == Price.from_string("0.55")
    assert result.total_cost == Decimal("0.550000")


def test_marketable_price_limit_and_missing_side_can_miss() -> None:
    limit = simulate(order(limit="0.44"), quote())
    assert limit.status is FillStatus.MISSED
    assert limit.reason is FillReason.LIMIT_NOT_MARKETABLE
    no_book = simulate(order(), quote(ask=None, ask_size="0"))
    assert no_book.status is FillStatus.MISSED
    assert no_book.reason is FillReason.NO_EXECUTABLE_BOOK
    fractional_only = simulate(order(quantity=1), quote(ask_size="0.9"))
    assert fractional_only.filled_quantity == Quantity(0)
    assert fractional_only.remaining_quantity == Quantity(1)


def test_resting_queue_models_bound_optimistic_and_conservative_partial_fills() -> None:
    proposal = order(style=ExecutionStyle.MAKER, limit="0.40", quantity=10)
    evidence = resting_evidence(Decimal(10), Decimal(3))
    optimistic = simulate(proposal, queue=QueueModel.OPTIMISTIC, evidence=evidence)
    conservative = simulate(proposal, queue=QueueModel.CONSERVATIVE, evidence=evidence)
    assert optimistic.status is FillStatus.COMPLETE
    assert optimistic.filled_quantity == Quantity(10)
    assert optimistic.reason is FillReason.RESTING_VOLUME
    assert conservative.status is FillStatus.PARTIAL
    assert conservative.filled_quantity == Quantity(7)
    assert conservative.remaining_quantity == Quantity(3)
    assert conservative.total_cost == Decimal("2.800000")


def test_resting_crossing_order_consumes_displayed_depth_at_market_price() -> None:
    proposal = order(style=ExecutionStyle.MAKER, limit="0.50", quantity=5)
    result = simulate(
        proposal,
        quote(ask="0.45", ask_size="2"),
        evidence=resting_evidence(Decimal(0), Decimal(0)),
    )
    assert result.status is FillStatus.PARTIAL
    assert result.execution_style is ExecutionStyle.TAKER
    assert result.reason is FillReason.MAKER_CROSSED_BOOK
    assert result.execution_price == Price.from_string("0.45")
    assert result.filled_quantity == Quantity(2)


def test_resting_trade_volume_beyond_queue_is_missed_when_insufficient() -> None:
    result = simulate(
        order(style=ExecutionStyle.MAKER, limit="0.40", quantity=3),
        queue=QueueModel.CONSERVATIVE,
        evidence=resting_evidence(Decimal(2), Decimal(2)),
    )
    assert result.status is FillStatus.MISSED
    assert result.reason is FillReason.QUEUE_UNFILLED
    assert result.execution_price is None


def test_stale_unhealthy_or_invalid_clock_quote_cannot_fill() -> None:
    stale = replace(quote(), event_timestamp=NOW - timedelta(seconds=6))
    result = simulate(order(), stale)
    assert result.status is FillStatus.MISSED
    assert result.reason is FillReason.DATA_UNUSABLE
    degraded = simulate(order(), quote(status=SourceStatus.DEGRADED))
    assert degraded.reason is FillReason.DATA_UNUSABLE
    invalid_time = simulate_fill(
        order(),
        quote(),
        queue_model=QueueModel.CONSERVATIVE,
        now=datetime(2026, 10, 1, 12),
        maximum_age_ms=1000,
    )
    assert invalid_time.reason is FillReason.DATA_UNUSABLE


def test_invalid_order_queue_and_venue_inputs_are_rejected() -> None:
    with pytest.raises(FillSimulationError, match="Wait decisions"):
        order(style=ExecutionStyle.WAIT)
    with pytest.raises(FillSimulationError, match="positive"):
        simulate_fill(
            order(), quote(), queue_model=QueueModel.CONSERVATIVE, now=NOW, maximum_age_ms=0
        )
    with pytest.raises(FillSimulationError, match="Susquehanna"):
        simulate(order(), quote(venue=Venue.KALSHI))
    with pytest.raises(FillSimulationError, match="requires post-placement"):
        simulate(order(style=ExecutionStyle.MAKER))
    with pytest.raises(FillSimulationError, match="bounded Decimals"):
        resting_evidence(Decimal("NaN"), Decimal(0))
    with pytest.raises(FillSimulationError, match="explicit"):
        simulate_fill(order(), quote(), queue_model="optimistic", now=NOW, maximum_age_ms=1000)  # type: ignore[arg-type]


def test_invalid_order_and_fill_result_invariants_are_rejected() -> None:
    with pytest.raises(FillSimulationError, match="identifier"):
        SimulatedOrder(
            "bad",  # type: ignore[arg-type]
            ContractSide.YES,
            ExecutionStyle.TAKER,
            Price(1),
            Quantity(1),
            MARKET,
            Identifier("susq:market"),
            NOW,
        )
    with pytest.raises(FillSimulationError, match="typed"):
        SimulatedOrder(
            Identifier("sim:x"),
            "YES",  # type: ignore[arg-type]
            ExecutionStyle.TAKER,
            Price(1),
            Quantity(1),
            MARKET,
            Identifier("susq:market"),
            NOW,
        )
    with pytest.raises(FillSimulationError, match="canonical"):
        SimulatedOrder(
            Identifier("sim:x"),
            ContractSide.YES,
            ExecutionStyle.TAKER,
            1,  # type: ignore[arg-type]
            Quantity(1),
            MARKET,
            Identifier("susq:market"),
            NOW,
        )
    with pytest.raises(FillSimulationError, match="positive"):
        order(quantity=0)
    with pytest.raises(FillSimulationError, match="execution style must be typed"):
        replace(simulate(order()), execution_style="taker")  # type: ignore[arg-type]
    with pytest.raises(FillSimulationError, match="reconcile"):
        FillResult(
            Identifier("sim:x"),
            FillStatus.MISSED,
            FillReason.QUEUE_UNFILLED,
            ExecutionStyle.MAKER,
            Quantity(1),
            Quantity(0),
            Quantity(0),
            None,
            Decimal(0),
            QueueModel.OPTIMISTIC,
        )
    with pytest.raises(FillSimulationError, match="Missed fill"):
        FillResult(
            Identifier("sim:x"),
            FillStatus.MISSED,
            FillReason.QUEUE_UNFILLED,
            ExecutionStyle.MAKER,
            Quantity(1),
            Quantity(1),
            Quantity(0),
            Price(1),
            Decimal(1),
            QueueModel.OPTIMISTIC,
        )
    with pytest.raises(FillSimulationError, match="Executed fill"):
        FillResult(
            Identifier("sim:x"),
            FillStatus.PARTIAL,
            FillReason.MARKETABLE_DEPTH,
            ExecutionStyle.TAKER,
            Quantity(1),
            Quantity(0),
            Quantity(1),
            None,
            Decimal(0),
            QueueModel.OPTIMISTIC,
        )
    with pytest.raises(FillSimulationError, match="finite and nonnegative"):
        FillResult(
            Identifier("sim:x"),
            FillStatus.COMPLETE,
            FillReason.MARKETABLE_DEPTH,
            ExecutionStyle.TAKER,
            Quantity(1),
            Quantity(1),
            Quantity(0),
            Price(1),
            Decimal(-1),
            QueueModel.OPTIMISTIC,
        )


def test_bad_simulator_types_and_no_side_of_book_miss() -> None:
    with pytest.raises(FillSimulationError, match="typed simulated order"):
        simulate_fill(None, quote(), queue_model=QueueModel.OPTIMISTIC, now=NOW, maximum_age_ms=100)  # type: ignore[arg-type]
    with pytest.raises(FillSimulationError, match="typed simulated order"):
        simulate_fill(order(), None, queue_model=QueueModel.OPTIMISTIC, now=NOW, maximum_age_ms=100)  # type: ignore[arg-type]
    no_order = order(side=ContractSide.NO, limit="0.50")
    result = simulate(no_order, quote(bid=None, bid_size="0"))
    assert result.status is FillStatus.MISSED
    assert result.reason is FillReason.NO_EXECUTABLE_BOOK
    maker_result = simulate(
        order(side=ContractSide.NO, style=ExecutionStyle.MAKER, limit="0.50", quantity=2),
        quote(bid=None, bid_size="0"),
        queue=QueueModel.OPTIMISTIC,
        evidence=resting_evidence(Decimal(2), Decimal(0)),
    )
    assert maker_result.status is FillStatus.COMPLETE
    assert maker_result.execution_price == Price.from_string("0.50")


def test_queue_depth_decimal_validation_covers_bounds() -> None:
    with pytest.raises(FillSimulationError, match="bounded Decimals"):
        resting_evidence(Decimal(-1), Decimal(0))
    with pytest.raises(FillSimulationError, match="bounded Decimals"):
        resting_evidence(Decimal("1E-19"), Decimal(0))
    with pytest.raises(FillSimulationError, match="bounded Decimals"):
        resting_evidence("1", Decimal(0))  # type: ignore[arg-type]


def test_spec_crossing_maker_with_fractional_depth_is_a_miss() -> None:
    result = simulate(
        order(style=ExecutionStyle.MAKER),
        quote(ask_size="0.9"),
        evidence=resting_evidence(Decimal(0), Decimal(0)),
    )
    assert result.status is FillStatus.MISSED
    assert result.execution_price is None
    assert result.total_cost == 0


def test_spec_fill_market_identity_and_temporal_evidence_are_bound() -> None:
    proposal = order(style=ExecutionStyle.MAKER, limit="0.4")
    for book in (
        replace(quote(), market=replace(MARKET, district="03")),
        replace(quote(), venue_market_id=Identifier("wrong")),
    ):
        with pytest.raises(FillSimulationError, match="identity"):
            simulate(proposal, book, evidence=resting_evidence(Decimal(2), Decimal(0)))
    for proof in (
        RestingTradeEvidence(Decimal(2), Decimal(0), Identifier("wrong"), NOW),
        RestingTradeEvidence(Decimal(2), Decimal(0), proposal.order_id, NOW - timedelta(seconds=1)),
        RestingTradeEvidence(Decimal(2), Decimal(0), proposal.order_id, NOW + timedelta(seconds=1)),
    ):
        with pytest.raises(FillSimulationError, match="after placement"):
            simulate(proposal, evidence=proof)
    assert (
        simulate(replace(proposal, created_at=NOW + timedelta(seconds=1))).status
        is FillStatus.MISSED
    )


def test_spec_fill_status_and_cost_cannot_disagree_with_quantities() -> None:
    complete = simulate(order())
    with pytest.raises(FillSimulationError, match="status must agree"):
        replace(complete, status=FillStatus.PARTIAL)
    with pytest.raises(FillSimulationError, match="equal executed"):
        replace(complete, total_cost=Decimal(0))
    with pytest.raises(FillSimulationError, match="finite and nonnegative"):
        replace(complete, total_cost=Decimal("NaN"))


def test_queue_subtraction_does_not_round_up_under_caller_precision() -> None:
    from decimal import Inexact, localcontext

    proposal = order(style=ExecutionStyle.MAKER, limit="0.4", quantity=10)
    proof = resting_evidence(Decimal("10.01"), Decimal("0.02"))
    expected = simulate(proposal, evidence=proof)
    assert expected.filled_quantity.units == 9
    with localcontext() as context:
        context.prec = 2
        context.Emax = 2
        context.Emin = -2
        context.traps[Inexact] = True
        assert simulate(proposal, evidence=proof) == expected


@given(
    volume_cents=st.integers(0, 10000),
    queue_cents=st.integers(0, 10000),
    quantity=st.integers(1, 100),
)
def test_fill_quantity_and_cash_match_integer_oracle(
    volume_cents: int, queue_cents: int, quantity: int
) -> None:
    proposal = order(style=ExecutionStyle.MAKER, limit="0.4", quantity=quantity)
    result = simulate(
        proposal, evidence=resting_evidence(Decimal(volume_cents) / 100, Decimal(queue_cents) / 100)
    )
    expected = min(quantity, max(0, volume_cents - queue_cents) // 100)
    assert result.filled_quantity.units == expected
    assert result.remaining_quantity.units == quantity - expected
    assert result.total_cost == Decimal(expected) * Decimal("0.4")
