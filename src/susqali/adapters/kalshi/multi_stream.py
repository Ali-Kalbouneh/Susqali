"""Read-only, bounded shared Kalshi orderbook subscriptions."""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime

from websockets.exceptions import WebSocketException

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.multiplex import KalshiBookMultiplexer
from susqali.adapters.kalshi.stream import KALSHI_WS_URL
from susqali.adapters.normalize import from_kalshi_book
from susqali.adapters.streaming import (
    ConnectFactory,
    QuoteObserver,
    QuoteWindow,
    SourceObserver,
    StreamError,
    StreamResult,
    commit_source,
    connect_readonly,
    epoch_ms,
    ignore_quote,
    ignore_source,
    message_object,
    utc_now,
    validate_duration,
)
from susqali.domain.values import Identifier, MarketKey


async def run_kalshi_multi_stream(
    credentials: KalshiCredentials,
    *,
    markets: tuple[tuple[str, MarketKey], ...],
    duration_seconds: int = 30,
    continuous: bool = False,
    connector: ConnectFactory = connect_readonly,
    on_quote: QuoteObserver = ignore_quote,
    source_for_market: Callable[[MarketKey], SourceObserver] = lambda market: ignore_source,
    on_invalidate: Callable[[MarketKey], None] = lambda market: None,
    clock: Callable[[], datetime] = utc_now,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    snapshot_interval_seconds: int = 3,
    snapshot_timeout_seconds: int = 2,
) -> StreamResult:
    validate_duration(duration_seconds, continuous=continuous)
    if (
        not isinstance(markets, tuple)
        or not 1 <= len(markets) <= 50
        or any(
            not isinstance(ticker, str)
            or re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,99}", ticker) is None
            or not isinstance(market, MarketKey)
            for ticker, market in markets
        )
        or len({ticker for ticker, _ in markets}) != len(markets)
        or len({market for _, market in markets}) != len(markets)
        or type(snapshot_interval_seconds) is not int
        or not 1 <= snapshot_interval_seconds <= 60
        or type(snapshot_timeout_seconds) is not int
        or not 1 <= snapshot_timeout_seconds <= 10
    ):
        raise StreamError("kalshi_multi_scope_invalid")
    scope = dict(markets)
    deadline = time.monotonic() + duration_seconds
    connections = subscriptions = snapshots = updates = resyncs = failures = 0
    quotes = QuoteWindow(continuous=continuous)
    fault = None

    def invalidate() -> None:
        for market in scope.values():
            on_invalidate(market)

    try:
        while (
            time.monotonic() < deadline
            and (continuous or failures < 3)
            and (continuous or quotes.total < 10000)
        ):
            state = KalshiBookMultiplexer(tuple(Identifier(ticker) for ticker in scope))
            acknowledged_sid = None
            request_id = 1
            refresh_pending: set[str] = set()
            refresh_due = time.monotonic() + snapshot_interval_seconds
            refresh_deadline = 0.0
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
                                        "market_tickers": list(scope),
                                    },
                                }
                            )
                        )
                        while time.monotonic() < deadline and (continuous or quotes.total < 10000):
                            now = time.monotonic()
                            initialized = len(state.books) == len(scope)
                            if refresh_pending and now >= refresh_deadline:
                                raise StreamError("kalshi_multi_refresh_timeout")
                            if initialized and not refresh_pending and now >= refresh_due:
                                assert acknowledged_sid is not None
                                request_id += 1
                                refresh_pending = set(scope)
                                refresh_deadline = now + snapshot_timeout_seconds
                                await ws.send(
                                    json.dumps(
                                        {
                                            "id": request_id,
                                            "cmd": "update_subscription",
                                            "params": {
                                                "sids": [acknowledged_sid],
                                                "market_tickers": list(scope),
                                                "action": "get_snapshot",
                                            },
                                        }
                                    )
                                )
                            timeout = (
                                refresh_deadline - now
                                if refresh_pending
                                else refresh_due - now
                                if initialized
                                else 10
                            )
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.001, timeout))
                            except TimeoutError:
                                if len(state.books) != len(scope):
                                    raise StreamError("kalshi_multi_snapshot_timeout") from None
                                continue
                            item = message_object(raw)
                            kind = item.get("type")
                            if kind == "subscribed":
                                msg = item.get("msg")
                                if (
                                    not isinstance(msg, dict)
                                    or msg.get("channel") != "orderbook_delta"
                                ):
                                    raise StreamError("kalshi_multi_subscription_mismatch")
                                sid = msg.get("sid")
                                if type(sid) is not int or sid < 0 or acknowledged_sid is not None:
                                    raise StreamError("kalshi_multi_subscription_mismatch")
                                acknowledged_sid = sid
                                subscriptions += 1
                                continue
                            body = item.get("msg")
                            ticker = body.get("market_ticker") if isinstance(body, dict) else None
                            if (
                                kind not in ("orderbook_snapshot", "orderbook_delta")
                                or not isinstance(ticker, str)
                                or ticker not in scope
                            ):
                                raise StreamError("kalshi_multi_message_scope_invalid")
                            assert isinstance(ticker, str)
                            market = scope[ticker]
                            observed = clock()
                            await commit_source(
                                source_for_market(market),
                                "kalshi_snapshot"
                                if kind == "orderbook_snapshot"
                                else "kalshi_delta",
                                raw,
                                observed,
                                connections,
                            )
                            if acknowledged_sid is None or item.get("sid") != acknowledged_sid:
                                raise StreamError("kalshi_multi_subscription_mismatch")
                            if refresh_pending and time.monotonic() >= refresh_deadline:
                                raise StreamError("kalshi_multi_refresh_timeout")
                            response_id = item.get("id")
                            initial_reply = response_id == 1 and not initialized
                            refresh_reply = response_id == request_id and ticker in refresh_pending
                            if "id" in item and (
                                kind != "orderbook_snapshot"
                                or type(response_id) is not int
                                or not (initial_reply or refresh_reply)
                            ):
                                raise StreamError("kalshi_multi_refresh_scope_invalid")
                            book = state.accept(raw, snapshot=kind == "orderbook_snapshot")
                            quote = from_kalshi_book(
                                book, market=market, received_timestamp=observed
                            )
                            # Full validated derived book replaces canonical state.
                            # The raw source retains the subscription-wide cursor;
                            # it is not a contiguous per-market canonical cursor.
                            quote = replace(quote, sequence=None)
                            on_quote(quote, "snapshot")
                            quotes.append(quote)
                            snapshots += kind == "orderbook_snapshot"
                            updates += kind == "orderbook_delta"
                            if response_id == request_id and ticker in refresh_pending:
                                refresh_pending.remove(ticker)
                                if not refresh_pending:
                                    refresh_due = time.monotonic() + snapshot_interval_seconds
                            elif not initialized and len(state.books) == len(scope):
                                refresh_due = time.monotonic() + snapshot_interval_seconds
                            fault = None
            except (TimeoutError, OSError, WebSocketException, StreamError, ValueError):
                invalidate()
                if time.monotonic() >= deadline:
                    break
                failures += 1
                resyncs += 1
                fault = "kalshi_multi_resnapshot_required"
                await sleeper(min(2 ** min(failures - 1, 5), max(0, deadline - time.monotonic())))
    finally:
        invalidate()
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
