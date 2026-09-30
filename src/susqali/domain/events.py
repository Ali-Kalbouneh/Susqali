"""Immutable canonical top-of-book observations for the foundation replay."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from susqali.domain.values import DomainError, Identifier, MarketKey, Price, Quantity, Venue, utc


class SourceStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    STALE = "stale"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class QuoteEvent:
    event_id: Identifier
    market: MarketKey
    venue: Venue
    venue_market_id: Identifier
    best_bid: Price | None
    best_ask: Price | None
    bid_size: Quantity
    ask_size: Quantity
    event_timestamp: datetime
    received_timestamp: datetime
    status: SourceStatus
    sequence: int | None = None

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, Identifier) for value in (self.event_id, self.venue_market_id)
        ):
            raise DomainError("Quote identifiers must be validated")
        if not isinstance(self.market, MarketKey) or not isinstance(self.venue, Venue):
            raise DomainError("Quote market and venue must be validated")
        if not isinstance(self.status, SourceStatus):
            raise DomainError("Quote health must be explicit")
        for price, size in ((self.best_bid, self.bid_size), (self.best_ask, self.ask_size)):
            if price is not None and not isinstance(price, Price):
                raise DomainError("Quote prices must use canonical ticks")
            if not isinstance(size, Quantity) or (price is None and size.units != 0):
                raise DomainError("A missing quote side must have zero depth")
        if (
            self.best_bid is not None
            and self.best_ask is not None
            and self.best_bid > self.best_ask
        ):
            raise DomainError("Crossed canonical book requires adapter repair")
        if self.sequence is not None and (type(self.sequence) is not int or self.sequence < 0):
            raise DomainError("Sequence must be a nonnegative integer or absent")
        object.__setattr__(self, "event_timestamp", utc(self.event_timestamp))
        object.__setattr__(self, "received_timestamp", utc(self.received_timestamp))

    def is_fresh(self, now: datetime, maximum_age_ms: int) -> bool:
        """A conservative top-of-book diagnostic; never constitutes trading approval.

        Both timestamps must be within the age bound and not in the future.
        No wall clock is read. Clock skew and invalid bounds fail closed.
        """
        if type(maximum_age_ms) is not int or maximum_age_ms <= 0:
            raise DomainError("Freshness bound must be a positive integer")
        now = utc(now)
        if self.status != SourceStatus.HEALTHY:
            return False
        for timestamp in (self.event_timestamp, self.received_timestamp):
            delta = now - timestamp
            age_us = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
            if not 0 <= age_us <= maximum_age_ms * 1000:
                return False
        return True


@dataclass(frozen=True, slots=True)
class MarketDataQuote:
    """Canonical top-of-book observation preserving fractional venue depth."""

    event_id: Identifier
    market: MarketKey
    venue: Venue
    venue_market_id: Identifier
    best_bid: Price | None
    best_ask: Price | None
    bid_size: Decimal
    ask_size: Decimal
    event_timestamp: datetime
    received_timestamp: datetime
    status: SourceStatus
    sequence: int | None = None

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, Identifier) for value in (self.event_id, self.venue_market_id)
        ):
            raise DomainError("Market-data identifiers must be validated")
        if not isinstance(self.market, MarketKey) or not isinstance(self.venue, Venue):
            raise DomainError("Market-data market and venue must be validated")
        if not isinstance(self.status, SourceStatus):
            raise DomainError("Market-data health must be explicit")
        if self.best_bid is not None and not isinstance(self.best_bid, Price):
            raise DomainError("Market-data bid must use canonical ticks")
        if self.best_ask is not None and not isinstance(self.best_ask, Price):
            raise DomainError("Market-data ask must use canonical ticks")
        for price, size in ((self.best_bid, self.bid_size), (self.best_ask, self.ask_size)):
            if not isinstance(size, Decimal) or not size.is_finite() or size < 0:
                raise DomainError("Market-data depth must be a finite nonnegative Decimal")
            parts = size.as_tuple()
            if len(parts.digits) > 36 or not isinstance(parts.exponent, int):
                raise DomainError("Market-data depth exceeds supported precision")
            if parts.exponent < -18 or parts.exponent > 18 or size.adjusted() > 18:
                raise DomainError("Market-data depth exceeds supported bounds")
            if price is None and size != 0:
                raise DomainError("Missing market-data side must have zero depth")
        if (
            self.best_bid is not None
            and self.best_ask is not None
            and self.best_bid > self.best_ask
        ):
            raise DomainError("Crossed canonical book requires adapter repair")
        if self.sequence is not None and (type(self.sequence) is not int or self.sequence < 0):
            raise DomainError("Sequence must be a nonnegative integer or absent")
        object.__setattr__(self, "event_timestamp", utc(self.event_timestamp))
        object.__setattr__(self, "received_timestamp", utc(self.received_timestamp))

    def is_fresh(self, now: datetime, maximum_age_ms: int) -> bool:
        """Fail closed on unhealthy, stale, future-dated, or invalid time bounds."""
        if type(maximum_age_ms) is not int or maximum_age_ms <= 0:
            raise DomainError("Freshness bound must be a positive integer")
        now = utc(now)
        if self.status != SourceStatus.HEALTHY:
            return False
        for timestamp in (self.event_timestamp, self.received_timestamp):
            delta = now - timestamp
            age_us = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
            if not 0 <= age_us <= maximum_age_ms * 1000:
                return False
        return True
