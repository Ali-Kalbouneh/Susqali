from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, localcontext

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.events import QuoteEvent, SourceStatus
from susqali.domain.values import (
    MAX_QUANTITY,
    PRICE_SCALE,
    DomainError,
    Identifier,
    MarketKey,
    Office,
    Party,
    Price,
    Quantity,
    Venue,
    utc,
)


def quote() -> QuoteEvent:
    timestamp = datetime(2026, 9, 28, 12, tzinfo=UTC)
    return QuoteEvent(
        Identifier("fixture:1"),
        MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC),
        Venue.SUSQ,
        Identifier("fixture:market"),
        Price(400000),
        Price(600000),
        Quantity(10),
        Quantity(20),
        timestamp,
        timestamp,
        SourceStatus.HEALTHY,
        0,
    )


@given(st.integers(min_value=0, max_value=PRICE_SCALE))
def test_price_complement_and_roundtrip(ticks: int) -> None:
    price = Price(ticks)
    assert price.complement().ticks + ticks == PRICE_SCALE
    assert price.complement().complement() == price
    assert Price.from_string(str(price.decimal())) == price


@given(
    st.integers(min_value=0, max_value=PRICE_SCALE),
    st.integers(min_value=0, max_value=MAX_QUANTITY),
)
def test_cost_is_exact_regardless_of_decimal_context(ticks: int, units: int) -> None:
    with localcontext() as context:
        context.prec = 2
        actual = Price(ticks).cost(Quantity(units))
    numerator, denominator = actual.as_integer_ratio()
    assert numerator * PRICE_SCALE == ticks * units * denominator
    assert actual >= 0


@pytest.mark.parametrize("value", [-1, PRICE_SCALE + 1, True, 0.5, "500000", None])
def test_invalid_price_types(value: object) -> None:
    with pytest.raises(DomainError):
        Price(value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "value",
    [
        "NaN",
        "Infinity",
        "-0.1",
        "1.1",
        "1e-6",
        "0.0000001",
        " 0.5",
        ".5",
        "0.50\n",
        "\u0660.\u0665",
        "",
        0.5,
    ],
)
def test_invalid_decimal_inputs(value: object) -> None:
    with pytest.raises(DomainError):
        Price.from_string(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [-1, MAX_QUANTITY + 1, True, 1.0, "1"])
def test_invalid_quantities(value: object) -> None:
    with pytest.raises(DomainError):
        Quantity(value)  # type: ignore[arg-type]


def test_valid_numeric_boundaries() -> None:
    assert Price.from_string("0").cost(Quantity(10)) == Decimal("0")
    assert Price.from_string("1").cost(Quantity(10)) == Decimal("10")
    assert Price.from_string("0.000001").ticks == 1
    with pytest.raises(DomainError):
        Price(1).cost(1)  # type: ignore[arg-type]
    with pytest.raises(FrozenInstanceError):
        Price(1).ticks = 2  # type: ignore[misc]


@given(
    st.datetimes(
        timezones=st.timezones(), min_value=datetime(2000, 1, 2), max_value=datetime(2099, 12, 30)
    )
)
def test_utc_conversion_preserves_instant(value: datetime) -> None:
    normalized = utc(value)
    assert normalized.tzinfo == UTC
    assert normalized - value == timedelta(0)


def test_naive_time_is_rejected() -> None:
    with pytest.raises(DomainError):
        utc(datetime(2026, 1, 1))
    with pytest.raises(DomainError):
        utc("2026-01-01")  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["", "a b", "a\n", "x" * 129, "🔑", "|", 4])
def test_identifiers_reject_ambiguous_content(value: object) -> None:
    with pytest.raises(DomainError):
        Identifier(value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"election_date": datetime(2026, 11, 3)},
        {"party": "democratic"},
        {"office": "house"},
        {"jurisdiction": "al"},
        {"jurisdiction": "US"},
        {"district": "2"},
        {"district": None},
        {"office": Office.SENATE},
        {"variant": "bad|key"},
    ],
)
def test_market_key_boundaries(changes: dict[str, object]) -> None:
    with pytest.raises(DomainError):
        replace(quote().market, **changes)  # type: ignore[arg-type]


def test_control_key_and_identity() -> None:
    market = MarketKey(date(2026, 11, 3), Office.SENATE_CONTROL, "US", None, Party.REPUBLICAN)
    assert market.stable_key() == "2026-11-03|senate_control|US|-|republican|party_winner"
    with pytest.raises(DomainError):
        replace(market, jurisdiction="AL")
    assert (
        quote().market.stable_key() != replace(quote().market, party=Party.REPUBLICAN).stable_key()
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"event_id": "raw"},
        {"market": None},
        {"venue": "susq"},
        {"status": "healthy"},
        {"best_bid": 0.5},
        {"bid_size": 10},
        {"best_bid": None},
        {"best_bid": Price(700000)},
        {"sequence": -1},
        {"sequence": True},
        {"event_timestamp": datetime(2026, 1, 1)},
    ],
)
def test_quote_validation(changes: dict[str, object]) -> None:
    with pytest.raises(DomainError):
        replace(quote(), **changes)  # type: ignore[arg-type]


def test_quote_time_normalization_and_missing_side() -> None:
    event = quote()
    converted = replace(
        event,
        event_timestamp=event.event_timestamp.astimezone(timezone(timedelta(hours=-4))),
        best_bid=None,
        bid_size=Quantity(0),
        sequence=None,
    )
    assert converted.event_timestamp == event.event_timestamp
    assert converted.event_timestamp.tzinfo == UTC


def test_freshness_edges_and_clock_skew() -> None:
    event = quote()
    assert event.is_fresh(event.received_timestamp + timedelta(milliseconds=5000), 5000)
    assert not event.is_fresh(event.received_timestamp + timedelta(microseconds=5000001), 5000)
    assert not event.is_fresh(event.received_timestamp - timedelta(microseconds=1), 5000)
    assert not replace(event, status=SourceStatus.STALE).is_fresh(event.received_timestamp, 5000)
    assert not replace(
        event, received_timestamp=event.received_timestamp + timedelta(seconds=1)
    ).is_fresh(event.event_timestamp, 5000)
    with pytest.raises(DomainError):
        event.is_fresh(event.received_timestamp, 0)
