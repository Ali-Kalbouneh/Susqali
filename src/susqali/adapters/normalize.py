"""Pure boundary conversion from validated venue books to canonical quotes."""

from __future__ import annotations

import hashlib
from datetime import datetime
from decimal import Decimal

from susqali.adapters.kalshi.orderbook import KalshiOrderBook
from susqali.adapters.polymarket.book import PolymarketBook
from susqali.adapters.susq.readonly import TournamentMarketDetail
from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import DomainError, Identifier, MarketKey, Price, Venue, utc


class NormalizationError(ValueError):
    """Validated venue data cannot be represented canonically without loss."""


def _price(value: Decimal | None) -> Price | None:
    if value is None:
        return None
    try:
        return Price.from_string(format(value, "f"))
    except DomainError:
        raise NormalizationError("Venue price exceeds canonical precision") from None


def _event_id(prefix: str, components: tuple[str, ...]) -> Identifier:
    digest = hashlib.sha256("|".join(components).encode("utf-8")).hexdigest()[:32]
    return Identifier(f"{prefix}:{digest}")


def from_kalshi_book(
    book: KalshiOrderBook,
    *,
    market: MarketKey,
    received_timestamp: datetime,
) -> MarketDataQuote:
    """Normalize a checked Kalshi top-of-book without rounding venue depth."""
    quote = book.best_quote()
    return MarketDataQuote(
        _event_id(
            "kalshi", (book.market_ticker.value, str(book.subscription_id), str(book.sequence))
        ),
        market,
        Venue.KALSHI,
        book.market_ticker,
        quote.yes_bid,
        quote.yes_ask,
        quote.yes_bid_size,
        quote.yes_ask_size,
        book.event_timestamp or book.sending_timestamp,
        utc(received_timestamp),
        SourceStatus.HEALTHY,
        book.sequence,
    )


def from_polymarket_book(
    book: PolymarketBook,
    *,
    market: MarketKey,
    received_timestamp: datetime,
) -> MarketDataQuote:
    """Normalize a full Polymarket book; no undocumented stream sequence assumed."""
    bid, ask = book.best_bid, book.best_ask
    identity = (book.token_id.value, book.timestamp.isoformat(), book.book_hash or "")
    return MarketDataQuote(
        _event_id("polymarket", identity),
        market,
        Venue.POLYMARKET,
        book.token_id,
        _price(bid.price if bid else None),
        _price(ask.price if ask else None),
        bid.size if bid else Decimal(0),
        ask.size if ask else Decimal(0),
        book.timestamp,
        utc(received_timestamp),
        SourceStatus.HEALTHY,
        None,
    )


def from_susq_market_detail(
    detail: TournamentMarketDetail,
    *,
    exchange_id: Identifier,
    expected_option: str,
    market: MarketKey,
    observed_at: datetime,
) -> MarketDataQuote:
    """Project a scoped exchange book, but mark it degraded: no source ts exists.

    `observed_at` is the caller's receipt/capture time only. It is deliberately
    not promoted to evidence of upstream quote freshness.
    """
    exchange = next((item for item in detail.exchanges if item.exchange_id == exchange_id), None)
    if exchange is None or exchange.option != expected_option:
        raise NormalizationError("Exchange identity or expected outcome does not match")
    bid_level = next((level for level in exchange.bids if level.price == exchange.best_bid), None)
    ask_level = next((level for level in exchange.asks if level.price == exchange.best_ask), None)
    observed = utc(observed_at)
    return MarketDataQuote(
        _event_id(
            "susq",
            (detail.market_id.value, exchange.exchange_id.value, observed.isoformat()),
        ),
        market,
        Venue.SUSQ,
        exchange.exchange_id,
        _price(exchange.best_bid),
        _price(exchange.best_ask),
        bid_level.quantity if bid_level else Decimal(0),
        ask_level.quantity if ask_level else Decimal(0),
        observed,
        observed,
        SourceStatus.DEGRADED,
        None,
    )
