"""Immutable canonical quote-stream state with explicit snapshot recovery."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import DomainError, Identifier, MarketKey, Venue, utc

MAX_STREAMS = 10_000


@dataclass(frozen=True, slots=True)
class StreamKey:
    venue: Venue
    venue_market_id: Identifier


@dataclass(frozen=True, slots=True)
class StreamState:
    key: StreamKey
    market: MarketKey
    quote: MarketDataQuote | None = None
    sequence: int | None = None
    synchronized: bool = False


@dataclass(frozen=True, slots=True)
class CanonicalMarketState:
    """Pure fold over canonical full-quote events; no clock or transport reads."""

    streams: tuple[StreamState, ...] = ()

    def __post_init__(self) -> None:
        if len(self.streams) > MAX_STREAMS:
            raise DomainError("Canonical stream limit exceeded")
        keys = [stream.key for stream in self.streams]
        if len(set(keys)) != len(keys):
            raise DomainError("Duplicate canonical stream")

    def accept_snapshot(self, quote: MarketDataQuote) -> CanonicalMarketState:
        """Replace one stream from a complete quote snapshot, restoring sync."""
        if not isinstance(quote, MarketDataQuote):
            raise DomainError("Expected canonical quote snapshot")
        key = StreamKey(quote.venue, quote.venue_market_id)
        current = self._find(key)
        if current is None and len(self.streams) >= MAX_STREAMS:
            raise DomainError("Canonical stream limit exceeded")
        # A market identity change for a venue ID is suspicious: reject by
        # retaining the stream only as unsynchronized until reviewed.
        if current is not None and current.market != quote.market:
            return self._replace(StreamState(key, current.market))
        healthy = quote.status == SourceStatus.HEALTHY
        return self._replace(StreamState(key, quote.market, quote, quote.sequence, healthy))

    def accept_update(self, quote: MarketDataQuote) -> CanonicalMarketState:
        """Accept contiguous quote updates; every anomaly invalidates that stream."""
        if not isinstance(quote, MarketDataQuote):
            raise DomainError("Expected canonical quote update")
        key = StreamKey(quote.venue, quote.venue_market_id)
        current = self._find(key)
        if current is None or not current.synchronized or current.quote is None:
            return self._invalidate(key, quote.market)
        if quote.market != current.market or quote.status != SourceStatus.HEALTHY:
            return self._invalidate(key, current.market)
        if quote.sequence is None or current.sequence is None:
            return self._invalidate(key, current.market)
        # Same event is harmless only when its complete canonical contents match.
        if quote.event_id == current.quote.event_id:
            return self if quote == current.quote else self._invalidate(key, current.market)
        if quote.sequence != current.sequence + 1:
            return self._invalidate(key, current.market)
        return self._replace(StreamState(key, current.market, quote, quote.sequence, True))

    def quote(self, venue: Venue, venue_market_id: Identifier) -> MarketDataQuote | None:
        """Return only a synchronized quote; missing/invalid state is fail-closed."""
        state = self._find(StreamKey(venue, venue_market_id))
        return state.quote if state is not None and state.synchronized else None

    def observation(self, venue: Venue, venue_market_id: Identifier) -> MarketDataQuote | None:
        """Expose last observation for diagnostics, even when it is unusable."""
        state = self._find(StreamKey(venue, venue_market_id))
        return state.quote if state is not None else None

    def invalidate_stream(self, venue: Venue, venue_market_id: Identifier) -> CanonicalMarketState:
        """Mark a disconnected or failed stream unusable while retaining diagnostics."""
        key = StreamKey(venue, venue_market_id)
        current = self._find(key)
        if current is None:
            return self
        return self._invalidate(key, current.market)

    def fresh_quote(
        self,
        venue: Venue,
        venue_market_id: Identifier,
        *,
        now: datetime,
        maximum_age_ms: int,
    ) -> MarketDataQuote | None:
        quote = self.quote(venue, venue_market_id)
        if quote is None:
            return None
        try:
            return quote if quote.is_fresh(utc(now), maximum_age_ms) else None
        except DomainError:
            return None

    def _find(self, key: StreamKey) -> StreamState | None:
        return next((stream for stream in self.streams if stream.key == key), None)

    def _replace(self, replacement: StreamState) -> CanonicalMarketState:
        streams = {stream.key: stream for stream in self.streams}
        streams[replacement.key] = replacement
        return CanonicalMarketState(
            tuple(
                streams[key]
                for key in sorted(
                    streams, key=lambda item: (item.venue.value, item.venue_market_id.value)
                )
            )
        )

    def _invalidate(self, key: StreamKey, market: MarketKey) -> CanonicalMarketState:
        current = self._find(key)
        if current is None:
            return self._replace(StreamState(key, market))
        return self._replace(
            StreamState(key, current.market, current.quote, current.sequence, False)
        )
