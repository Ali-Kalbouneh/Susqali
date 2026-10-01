from datetime import UTC, date, datetime
from decimal import Decimal

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Quantity, Venue
from susqali.risk.portfolio import ContractSide
from susqali.simulation.fills import QueueModel, SimulatedOrder, simulate_fill
from susqali.strategy.timing import ExecutionStyle


def test_partial_simulated_fill_reconciles_position_and_cash() -> None:
    now = datetime(2026, 10, 1, 12, tzinfo=UTC)
    quote = MarketDataQuote(
        Identifier("susq:fill-event"),
        MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC),
        Venue.SUSQ,
        Identifier("susq:fill-market"),
        Price.from_string("0.40"),
        Price.from_string("0.45"),
        Decimal("10"),
        Decimal("2.5"),
        now,
        now,
        SourceStatus.HEALTHY,
        1,
    )
    order = SimulatedOrder(
        Identifier("sim:fill-order"),
        ContractSide.YES,
        ExecutionStyle.TAKER,
        Price.from_string("0.50"),
        Quantity(5),
        quote.market,
        quote.venue_market_id,
        now,
    )

    fill = simulate_fill(
        order,
        quote,
        queue_model=QueueModel.CONSERVATIVE,
        now=now,
        maximum_age_ms=5_000,
    )

    simulated_position = fill.filled_quantity.units
    simulated_cash_spent = fill.total_cost
    assert simulated_position == 2
    assert simulated_cash_spent == Decimal("0.900000")
    assert simulated_position + fill.remaining_quantity.units == order.quantity.units
    assert fill.execution_price is not None
    assert fill.execution_price.cost(fill.filled_quantity) == simulated_cash_spent
