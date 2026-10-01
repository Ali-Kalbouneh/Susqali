from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from susqali.domain import market_state as market_state_module
from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.market_state import CanonicalMarketState, StreamKey, StreamState
from susqali.domain.values import DomainError, Identifier, MarketKey, Office, Party, Price, Venue


def quote_at(
    sequence: int | None, event_id: str, *, status: SourceStatus = SourceStatus.HEALTHY
) -> MarketDataQuote:
    stamp = datetime(2026, 9, 28, 12, tzinfo=UTC) + timedelta(seconds=(sequence or 0))
    return MarketDataQuote(
        Identifier(event_id),
        MarketKey(datetime(2026, 11, 3).date(), Office.HOUSE, "AL", "02", Party.DEMOCRATIC),
        Venue.SUSQ,
        Identifier("fixture:market"),
        Price(410000),
        Price(600000),
        Decimal("10.5"),
        Decimal("20"),
        stamp,
        stamp,
        status,
        sequence,
    )


def test_snapshot_update_and_stream_gap_recovery() -> None:
    first = quote_at(4, "fixture:4")
    second = quote_at(5, "fixture:5")
    gap = quote_at(7, "fixture:7")
    state = CanonicalMarketState().accept_snapshot(first)
    assert state.quote(Venue.SUSQ, first.venue_market_id) == first
    updated = state.accept_update(second)
    assert updated.quote(Venue.SUSQ, first.venue_market_id) == second
    broken = updated.accept_update(gap)
    assert broken.quote(Venue.SUSQ, first.venue_market_id) is None
    assert (
        broken.accept_update(quote_at(8, "fixture:8")).quote(Venue.SUSQ, first.venue_market_id)
        is None
    )
    restored = broken.accept_snapshot(quote_at(20, "fixture:20"))
    assert restored.quote(Venue.SUSQ, first.venue_market_id) == quote_at(20, "fixture:20")


def test_duplicate_delivery_idempotence_and_conflict_invalidation() -> None:
    event = quote_at(0, "fixture:0")
    state = CanonicalMarketState().accept_snapshot(event)
    assert state.accept_update(event) is state
    conflict = replace(event, best_bid=Price(420000))
    assert state.accept_update(conflict).quote(Venue.SUSQ, event.venue_market_id) is None


def test_unhealthy_snapshot_and_unsequenced_update_fail_closed() -> None:
    event = quote_at(0, "fixture:0")
    unhealthy = CanonicalMarketState().accept_snapshot(replace(event, status=SourceStatus.DOWN))
    assert unhealthy.quote(Venue.SUSQ, event.venue_market_id) is None
    state = CanonicalMarketState().accept_snapshot(event)
    unsequenced = replace(quote_at(1, "fixture:1"), sequence=None)
    assert state.accept_update(unsequenced).quote(Venue.SUSQ, event.venue_market_id) is None


def test_fresh_quote_requires_synchronized_healthy_timestamps() -> None:
    event = quote_at(0, "fixture:0")
    state = CanonicalMarketState().accept_snapshot(event)
    assert (
        state.fresh_quote(
            Venue.SUSQ,
            event.venue_market_id,
            now=event.received_timestamp + timedelta(seconds=5),
            maximum_age_ms=5000,
        )
        == event
    )
    assert (
        state.fresh_quote(
            Venue.SUSQ,
            event.venue_market_id,
            now=event.received_timestamp + timedelta(seconds=6),
            maximum_age_ms=5000,
        )
        is None
    )
    assert (
        state.fresh_quote(
            Venue.SUSQ,
            event.venue_market_id,
            now=event.received_timestamp - timedelta(seconds=1),
            maximum_age_ms=5000,
        )
        is None
    )


def test_market_data_quote_rejects_lossy_or_inconsistent_depth() -> None:
    event = quote_at(0, "fixture:0")
    for changes in (
        {"bid_size": 0.5},
        {"bid_size": Decimal("-1")},
        {"bid_size": Decimal("1e-19")},
        {"best_bid": None},
        {"sequence": True},
    ):
        with pytest.raises(DomainError):
            replace(event, **changes)


def test_market_data_quote_freshness_rejects_unhealthy_and_invalid_bounds() -> None:
    event = quote_at(0, "fixture:0")
    unhealthy = replace(event, status=SourceStatus.DEGRADED)
    assert not unhealthy.is_fresh(event.event_timestamp, 1000)
    with pytest.raises(DomainError):
        event.is_fresh(event.event_timestamp, 0)


def test_canonical_state_rejects_duplicate_and_over_limit_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = quote_at(0, "fixture:0")
    stream = StreamState(
        StreamKey(first.venue, first.venue_market_id),
        first.market,
        first,
        first.sequence,
        True,
    )
    with pytest.raises(DomainError, match="Duplicate"):
        CanonicalMarketState((stream, stream))
    monkeypatch.setattr(market_state_module, "MAX_STREAMS", 1)
    second = replace(first, venue_market_id=Identifier("fixture:other"))
    state = CanonicalMarketState().accept_snapshot(first)
    with pytest.raises(DomainError, match="limit"):
        state.accept_snapshot(second)


def test_snapshot_market_identity_change_invalidates_until_reviewed() -> None:
    first = quote_at(0, "fixture:0")
    replacement = replace(
        first,
        market=MarketKey(datetime(2026, 11, 3).date(), Office.HOUSE, "AL", "03", Party.DEMOCRATIC),
    )
    state = CanonicalMarketState().accept_snapshot(first).accept_snapshot(replacement)
    assert state.quote(Venue.SUSQ, first.venue_market_id) is None
    assert state.observation(Venue.SUSQ, first.venue_market_id) is None


def test_updates_without_state_or_with_wrong_market_or_status_invalidate() -> None:
    first = quote_at(2, "fixture:2")
    key = first.venue_market_id
    empty = CanonicalMarketState()
    assert empty.invalidate_stream(Venue.SUSQ, key) is empty
    assert empty.observation(Venue.SUSQ, key) is None
    assert empty.accept_update(first).quote(Venue.SUSQ, key) is None

    state = empty.accept_snapshot(first)
    wrong_market = replace(
        quote_at(3, "fixture:3"),
        market=MarketKey(datetime(2026, 11, 3).date(), Office.HOUSE, "AL", "03", Party.DEMOCRATIC),
    )
    wrong_market = replace(wrong_market, venue_market_id=key)
    assert state.accept_update(wrong_market).quote(Venue.SUSQ, key) is None
    unhealthy = replace(quote_at(3, "fixture:3"), venue_market_id=key, status=SourceStatus.DOWN)
    assert state.accept_update(unhealthy).quote(Venue.SUSQ, key) is None
    unsequenced_snapshot = replace(first, sequence=None)
    unsynced = empty.accept_snapshot(unsequenced_snapshot)
    assert unsynced.accept_update(quote_at(3, "fixture:3")).quote(Venue.SUSQ, key) is None


def test_snapshot_update_type_checks_and_invalid_freshness_time_fail_closed() -> None:
    state = CanonicalMarketState()
    event = quote_at(0, "fixture:0")
    with pytest.raises(DomainError, match="snapshot"):
        state.accept_snapshot(None)  # type: ignore[arg-type]
    with pytest.raises(DomainError, match="update"):
        state.accept_update(None)  # type: ignore[arg-type]
    synced = state.accept_snapshot(event)
    assert (
        synced.fresh_quote(
            Venue.SUSQ,
            event.venue_market_id,
            now=datetime(2026, 9, 28, 12),
            maximum_age_ms=1000,
        )
        is None
    )
