"""One-market read-only Kalshi subscription; gaps reconnect to a fresh snapshot."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime

from websockets.exceptions import WebSocketException

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.orderbook import KalshiBookSyncState
from susqali.adapters.normalize import from_kalshi_book
from susqali.adapters.streaming import (
    ConnectFactory,
    InvalidationObserver,
    QuoteObserver,
    QuoteWindow,
    SourceObserver,
    StreamError,
    StreamResult,
    commit_source,
    connect_readonly,
    epoch_ms,
    ignore_invalidation,
    ignore_quote,
    ignore_source,
    message_object,
    utc_now,
    validate_duration,
)
from susqali.domain.values import Identifier, MarketKey

KALSHI_WS_URL = "wss://api.elections.kalshi.com/trade-api/ws/v2"


async def run_kalshi_stream(
    credentials: KalshiCredentials,
    *,
    ticker: str,
    market: MarketKey,
    duration_seconds: int = 30,
    continuous: bool = False,
    connector: ConnectFactory = connect_readonly,
    on_quote: QuoteObserver = ignore_quote,
    on_source: SourceObserver = ignore_source,
    on_invalidate: InvalidationObserver = ignore_invalidation,
    clock: Callable[[], datetime] = utc_now,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> StreamResult:
    validate_duration(duration_seconds, continuous=continuous)
    if re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,99}", ticker) is None:
        raise StreamError("invalid_kalshi_ticker")
    deadline = time.monotonic() + duration_seconds
    connections = subscriptions = snapshots = updates = resyncs = failures = 0
    quotes = QuoteWindow(continuous=continuous)
    fault = None
    while (
        time.monotonic() < deadline
        and (continuous or failures < 3)
        and (continuous or quotes.total < 10000)
    ):
        state = KalshiBookSyncState(Identifier(ticker))
        try:
            async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                async with connector(
                    KALSHI_WS_URL, credentials.websocket_headers(epoch_ms(clock()))
                ) as ws:
                    connections += 1
                    await ws.send(
                        json.dumps(
                            {
                                "id": 1,
                                "cmd": "subscribe",
                                "params": {
                                    "channels": ["orderbook_delta"],
                                    "market_ticker": ticker,
                                },
                            }
                        )
                    )
                    while time.monotonic() < deadline and (continuous or quotes.total < 10000):
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=10)
                        except TimeoutError:
                            if state.usable_book is None:
                                raise StreamError("kalshi_initial_snapshot_timeout") from None
                            continue
                        item = message_object(raw)
                        kind = item.get("type")
                        if kind == "error":
                            raise StreamError("kalshi_subscription_rejected")
                        if kind == "subscribed":
                            msg = item.get("msg")
                            if not isinstance(msg, dict) or msg.get("channel") != "orderbook_delta":
                                raise StreamError("kalshi_subscription_mismatch")
                            subscriptions += 1
                            continue
                        if kind not in ("orderbook_snapshot", "orderbook_delta"):
                            raise StreamError("unexpected_kalshi_message")
                        state = (
                            state.accept_snapshot(raw)
                            if kind == "orderbook_snapshot"
                            else state.accept_delta(raw)
                        )
                        observed = clock()
                        await commit_source(
                            on_source,
                            "kalshi_snapshot" if kind == "orderbook_snapshot" else "kalshi_delta",
                            raw,
                            observed,
                            connections,
                        )
                        # A well-formed gap frame is evidence even when it cannot
                        # be applied. Persist it before invalidating the book.
                        if state.usable_book is None:
                            resyncs += 1
                            raise StreamError("kalshi_book_resnapshot_required")
                        quote = from_kalshi_book(
                            state.usable_book, market=market, received_timestamp=observed
                        )
                        quote = replace(
                            quote,
                            event_id=Identifier(f"session-{connections}:{quote.event_id.value}"),
                        )
                        on_quote(quote, "snapshot" if kind == "orderbook_snapshot" else "update")
                        quotes.append(quote)
                        snapshots += kind == "orderbook_snapshot"
                        updates += kind == "orderbook_delta"
                        fault = None
        except (TimeoutError, OSError, WebSocketException, StreamError, ValueError) as exc:
            on_invalidate()
            if time.monotonic() >= deadline:
                break
            failures += 1
            fault = str(exc) if isinstance(exc, StreamError) else "kalshi_connection_unavailable"
            # Reconnect invalidates the old book; never reuse it for new deltas.
            await sleeper(min(2 ** min(failures - 1, 5), max(0, deadline - time.monotonic())))
    on_invalidate()
    return StreamResult(
        "kalshi",
        connections,
        subscriptions,
        snapshots,
        updates,
        resyncs,
        failures,
        tuple(quotes.samples),
        fault,
        quotes.counts(),
    )
