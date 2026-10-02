"""Bounded read-only WebSocket plumbing and redacted health evidence."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol

from websockets.asyncio.client import connect
from websockets.exceptions import SecurityError

from susqali.domain.events import MarketDataQuote, SourceStatus


class StreamError(ValueError):
    pass


class Socket(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...


SourceObserver = Callable[[str, str | bytes, datetime, int], None]
QuoteObserver = Callable[[MarketDataQuote, str], None]
InvalidationObserver = Callable[[], None]


def ignore_source(kind: str, raw: str | bytes, at: datetime, connection: int) -> None:
    pass


async def commit_source(
    observer: SourceObserver, kind: str, raw: str | bytes, at: datetime, connection: int
) -> None:
    """Drain an in-flight durable write before cancellation can close a segment."""
    task = asyncio.create_task(asyncio.to_thread(observer, kind, raw, at, connection))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        finally:
            raise


def ignore_quote(quote: MarketDataQuote, kind: str) -> None:
    pass


def ignore_invalidation() -> None:
    pass


ConnectFactory = Callable[[str, dict[str, str]], AbstractAsyncContextManager[Socket]]


class _NoRedirectConnect(connect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        return SecurityError("websocket_redirect_rejected")


def connect_readonly(url: str, headers: dict[str, str]) -> AbstractAsyncContextManager[Socket]:
    # Protocol requests can contain tokens. Never enable websocket wire logging.
    logger = logging.getLogger("susqali.readonly.websocket")
    logger.disabled = True
    return _NoRedirectConnect(
        url,
        additional_headers=headers,
        logger=logger,
        open_timeout=10,
        close_timeout=2,
        ping_interval=20,
        ping_timeout=20,
        max_size=1_000_000,
        max_queue=32,
    )


def utc_now() -> datetime:
    return datetime.now(UTC)


def epoch_ms(at: datetime) -> int:
    elapsed = at - datetime(1970, 1, 1, tzinfo=UTC)
    return (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise StreamError("duplicate_message_field")
        result[key] = value
    return result


def message_object(raw: str | bytes) -> dict[str, object]:
    try:
        if len(raw) > 1_000_000:
            raise ValueError
        value = json.loads(raw, object_pairs_hook=_unique, parse_float=Decimal)
        if not isinstance(value, dict):
            raise ValueError
        return dict(value)
    except (ValueError, TypeError, UnicodeError):
        raise StreamError("invalid_stream_message") from None


@dataclass(frozen=True, slots=True)
class StreamResult:
    venue: str
    connections: int
    subscriptions: int
    snapshots: int
    updates: int
    resyncs: int
    failures: int
    quotes: tuple[MarketDataQuote, ...]
    last_fault: str | None
    observation_counts: tuple[int, int, int] | None = None

    def summary(self) -> dict[str, object]:
        counts = self.observation_counts or (
            len(self.quotes),
            sum(q.status is SourceStatus.HEALTHY for q in self.quotes),
            sum(q.status is SourceStatus.DEGRADED for q in self.quotes),
        )
        return {
            "venue": self.venue,
            "connections": self.connections,
            "subscriptions": self.subscriptions,
            "snapshots": self.snapshots,
            "updates": self.updates,
            "resyncs": self.resyncs,
            "failures": self.failures,
            "normalized_observations": counts[0],
            "healthy_observations": counts[1],
            "degraded_observations": counts[2],
            "last_fault": self.last_fault,
            "connection_closed": True,
            "order_submission_available": False,
            "mapping_approved": False,
        }


def validate_duration(duration_seconds: int, *, continuous: bool = False) -> None:
    if (
        type(continuous) is not bool
        or type(duration_seconds) is not int
        or not (1 <= duration_seconds <= (86400 if continuous else 300))
    ):
        raise StreamError("stream_duration_out_of_bounds")


class QuoteWindow:
    """Bounded diagnostic samples; durable callbacks receive every observation."""

    def __init__(self, *, continuous: bool) -> None:
        self.samples: deque[MarketDataQuote] = deque(maxlen=256 if continuous else 10000)
        self.total = self.healthy = self.degraded = 0

    def append(self, quote: MarketDataQuote) -> None:
        self.samples.append(quote)
        self.total += 1
        self.healthy += quote.status is SourceStatus.HEALTHY
        self.degraded += quote.status is SourceStatus.DEGRADED

    def counts(self) -> tuple[int, int, int]:
        return self.total, self.healthy, self.degraded
