import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.adapters.kalshi.orderbook import KalshiBookError, KalshiOrderBook
from susqali.adapters.normalize import (
    NormalizationError,
    from_kalshi_book,
    from_polymarket_book,
    from_susq_market_detail,
)
from susqali.adapters.polymarket.book import PolymarketBookSyncState, parse_book
from susqali.adapters.susq.readonly import parse_tournament_market_detail
from susqali.domain.events import SourceStatus
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, MarketKey, Office, Party, Venue

ROOT = Path(__file__).resolve().parents[1] / "fixtures"
MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
RECEIVED = datetime(2026, 9, 29, 20, tzinfo=UTC)


def test_susq_repeated_engine_capture_keeps_observation_identity(repo_root: Path) -> None:
    from tests.unit.test_susq_stream import state

    detail = state(repo_root).detail
    first = from_susq_market_detail(
        detail,
        exchange_id=Identifier("36"),
        expected_option="YES",
        market=MARKET,
        observed_at=RECEIVED,
    )
    repeated = from_susq_market_detail(
        detail,
        exchange_id=Identifier("36"),
        expected_option="YES",
        market=MARKET,
        observed_at=RECEIVED + timedelta(seconds=1),
    )
    assert first.event_id == repeated.event_id
    assert first.event_timestamp == repeated.event_timestamp
    assert first.received_timestamp != repeated.received_timestamp
    exchange = detail.exchanges[0]
    assert exchange.as_of is not None
    newer = replace(
        detail,
        exchanges=(
            replace(exchange, as_of=replace(exchange.as_of, sequence=exchange.as_of.sequence + 1)),
            *detail.exchanges[1:],
        ),
    )
    changed = from_susq_market_detail(
        newer,
        exchange_id=Identifier("36"),
        expected_option="YES",
        market=MARKET,
        observed_at=RECEIVED + timedelta(seconds=1),
    )
    assert changed.event_id != first.event_id


def test_kalshi_recorded_snapshot_delta_normalize_fold_and_recover() -> None:
    snapshot_raw = (ROOT / "kalshi/orderbook_snapshot.json").read_bytes()
    delta_raw = (ROOT / "kalshi/orderbook_delta.json").read_bytes()
    snapshot = KalshiOrderBook.from_snapshot(snapshot_raw)
    first = from_kalshi_book(snapshot, market=MARKET, received_timestamp=RECEIVED)
    assert first.bid_size == Decimal("333.00")

    state = CanonicalMarketState().accept_snapshot(first)
    delta = snapshot.apply_delta(delta_raw)
    second = from_kalshi_book(delta, market=MARKET, received_timestamp=RECEIVED)
    state = state.accept_update(second)
    assert state.quote(Venue.KALSHI, snapshot.market_ticker) == second
    assert second.bid_size == Decimal("279.00")

    broken_raw = json.loads(delta_raw)
    broken_raw["seq"] += 2
    with pytest.raises(KalshiBookError):
        snapshot.apply_delta(json.dumps(broken_raw))
    invalidated = state.accept_update(
        replace(
            second,
            event_id=Identifier("kalshi:gap"),
            sequence=(second.sequence or 0) + 2,
        )
    )
    assert invalidated.quote(Venue.KALSHI, snapshot.market_ticker) is None
    recovered = KalshiOrderBook.from_snapshot(snapshot_raw)
    restored = invalidated.accept_snapshot(
        from_kalshi_book(recovered, market=MARKET, received_timestamp=RECEIVED)
    )
    assert restored.quote(Venue.KALSHI, snapshot.market_ticker) is not None


def test_polymarket_full_book_normalizes_exact_depth_and_resnapshot() -> None:
    token = Identifier("yes-token-123")
    raw = (ROOT / "polymarket/book_snapshot.json").read_bytes()
    book = parse_book(raw, expected_token_id=token)
    quote = from_polymarket_book(book, market=MARKET, received_timestamp=RECEIVED)
    assert quote.venue == Venue.POLYMARKET
    assert quote.best_bid is not None and quote.best_bid.decimal() == Decimal("0.42")
    assert quote.bid_size == Decimal("12.5")
    assert quote.sequence is None  # schema does not document a sequence cursor

    stream = PolymarketBookSyncState(token).accept_book(raw)
    changed = stream.accept_price_change((ROOT / "polymarket/price_change.json").read_bytes())
    assert not changed.synchronized
    restored = changed.accept_book((ROOT / "polymarket/book_event.json").read_bytes())
    assert restored.synchronized
    canonical = CanonicalMarketState().accept_snapshot(quote)
    assert canonical.quote(Venue.POLYMARKET, token) == quote


def test_polymarket_price_precision_is_rejected_without_rounding() -> None:
    token = Identifier("yes-token-123")
    book = parse_book(
        (ROOT / "polymarket/book_snapshot.json").read_bytes(), expected_token_id=token
    )
    too_precise = replace(
        book,
        bids=(replace(book.bids[0], price=Decimal("0.1234567")),),
    )
    with pytest.raises(NormalizationError, match="precision"):
        from_polymarket_book(too_precise, market=MARKET, received_timestamp=RECEIVED)


def test_empty_venue_side_normalizes_to_missing_quote_and_zero_decimal_depth() -> None:
    token = Identifier("yes-token-123")
    book = parse_book(
        (ROOT / "polymarket/book_snapshot.json").read_bytes(), expected_token_id=token
    )
    one_sided = replace(book, bids=())
    quote = from_polymarket_book(one_sided, market=MARKET, received_timestamp=RECEIVED)
    assert quote.best_bid is None and quote.bid_size == Decimal(0)


def test_three_venue_snapshots_share_mapping_and_recover_after_disconnects() -> None:
    kalshi_book = KalshiOrderBook.from_snapshot(
        (ROOT / "kalshi/orderbook_snapshot.json").read_bytes()
    )
    kalshi_quote = from_kalshi_book(kalshi_book, market=MARKET, received_timestamp=RECEIVED)
    poly_book = parse_book(
        (ROOT / "polymarket/book_snapshot.json").read_bytes(),
        expected_token_id=Identifier("yes-token-123"),
    )
    poly_quote = from_polymarket_book(poly_book, market=MARKET, received_timestamp=RECEIVED)
    susq_detail = parse_tournament_market_detail(
        (ROOT / "susq/tournament_market_detail.json").read_bytes()
    )
    susq_quote = from_susq_market_detail(
        susq_detail,
        exchange_id=Identifier("exchange-36"),
        expected_option="YES",
        market=MARKET,
        observed_at=RECEIVED,
    )
    assert {kalshi_quote.market, poly_quote.market, susq_quote.market} == {MARKET}
    assert susq_quote.status == SourceStatus.DEGRADED

    state = CanonicalMarketState()
    state = state.accept_snapshot(kalshi_quote)
    state = state.accept_snapshot(poly_quote)
    state = state.accept_snapshot(susq_quote)
    assert state.quote(Venue.KALSHI, kalshi_quote.venue_market_id) == kalshi_quote
    assert state.quote(Venue.POLYMARKET, poly_quote.venue_market_id) == poly_quote
    assert state.quote(Venue.SUSQ, susq_quote.venue_market_id) is None
    assert state.observation(Venue.SUSQ, susq_quote.venue_market_id) == susq_quote
    evaluation_time = RECEIVED + timedelta(seconds=2)
    assert (
        state.fresh_quote(
            Venue.KALSHI,
            kalshi_quote.venue_market_id,
            now=evaluation_time,
            maximum_age_ms=5000,
        )
        == kalshi_quote
    )
    assert (
        state.fresh_quote(
            Venue.POLYMARKET,
            poly_quote.venue_market_id,
            now=evaluation_time,
            maximum_age_ms=5000,
        )
        == poly_quote
    )
    assert (
        state.fresh_quote(
            Venue.SUSQ,
            susq_quote.venue_market_id,
            now=evaluation_time,
            maximum_age_ms=5000,
        )
        is None
    )

    state = state.invalidate_stream(Venue.KALSHI, kalshi_quote.venue_market_id)
    state = state.invalidate_stream(Venue.POLYMARKET, poly_quote.venue_market_id)
    state = state.invalidate_stream(Venue.SUSQ, susq_quote.venue_market_id)
    assert state.quote(Venue.KALSHI, kalshi_quote.venue_market_id) is None
    assert state.quote(Venue.POLYMARKET, poly_quote.venue_market_id) is None
    assert state.quote(Venue.SUSQ, susq_quote.venue_market_id) is None

    state = state.accept_snapshot(kalshi_quote)
    restored_poly = from_polymarket_book(
        parse_book(
            (ROOT / "polymarket/book_event.json").read_bytes(),
            expected_token_id=Identifier("yes-token-123"),
        ),
        market=MARKET,
        received_timestamp=RECEIVED + timedelta(seconds=1),
    )
    state = state.accept_snapshot(restored_poly)
    restored_susq = from_susq_market_detail(
        parse_tournament_market_detail((ROOT / "susq/tournament_market_detail.json").read_bytes()),
        exchange_id=Identifier("exchange-36"),
        expected_option="YES",
        market=MARKET,
        observed_at=RECEIVED + timedelta(seconds=1),
    )
    state = state.accept_snapshot(restored_susq)
    assert state.quote(Venue.KALSHI, kalshi_quote.venue_market_id) == kalshi_quote
    assert state.quote(Venue.POLYMARKET, poly_quote.venue_market_id) == restored_poly
    assert (
        state.fresh_quote(
            Venue.KALSHI,
            kalshi_quote.venue_market_id,
            now=evaluation_time,
            maximum_age_ms=5000,
        )
        == kalshi_quote
    )
    assert (
        state.fresh_quote(
            Venue.POLYMARKET,
            restored_poly.venue_market_id,
            now=evaluation_time,
            maximum_age_ms=5000,
        )
        == restored_poly
    )
    assert state.quote(Venue.SUSQ, susq_quote.venue_market_id) is None
    assert state.observation(Venue.SUSQ, susq_quote.venue_market_id) == restored_susq
    assert (
        state.fresh_quote(
            Venue.SUSQ,
            restored_susq.venue_market_id,
            now=evaluation_time,
            maximum_age_ms=5000,
        )
        is None
    )
