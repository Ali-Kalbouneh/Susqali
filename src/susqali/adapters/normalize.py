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
        book.event_timestamp or book.sending_timestamp or utc(received_timestamp),
        utc(received_timestamp),
        SourceStatus.HEALTHY
        if book.event_timestamp or book.sending_timestamp
        else SourceStatus.DEGRADED,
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
    """Use engine capture time; legacy/database reads remain degraded.

    REST engine sequences need not be contiguous between polls. They are kept
    in the adapter DTO, not treated as canonical stream delta sequences.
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
            (
                detail.market_id.value,
                exchange.exchange_id.value,
                observed.isoformat() if exchange.as_of is None else exchange.as_of.at.isoformat(),
                "legacy" if exchange.as_of is None else str(exchange.as_of.sequence),
            ),
        ),
        market,
        Venue.SUSQ,
        exchange.exchange_id,
        _price(exchange.best_bid),
        _price(exchange.best_ask),
        bid_level.quantity if bid_level else Decimal(0),
        ask_level.quantity if ask_level else Decimal(0),
        exchange.as_of.at if exchange.as_of else observed,
        observed,
        SourceStatus.HEALTHY
        if exchange.as_of and detail.status == "open"
        else SourceStatus.DEGRADED,
        None,
    )
