"""Public CLOB stream with bounded authoritative snapshot recovery."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

from websockets.exceptions import WebSocketException

from susqali.adapters.normalize import from_polymarket_book
from susqali.adapters.polymarket.book import PolymarketBook, _time, parse_book
from susqali.adapters.public_http import PublicEndpoint, PublicTransport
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
    ignore_invalidation,
    ignore_quote,
    ignore_source,
    message_object,
    utc_now,
    validate_duration,
)
from susqali.domain.values import Identifier, MarketKey

POLYMARKET_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"


class _Resnapshot(StreamError):
    pass


class _MarketChanged(StreamError):
    pass


def market_messages(raw: str | bytes) -> tuple[dict[str, object], ...]:
    """Accept a single raw event or bounded initial book array, without duplicate keys."""
    if len(raw) > 1_000_000:
        raise StreamError("invalid_polymarket_frame")
    # Reuse the common duplicate-key and exact-number decoder for array contents.
    root = message_object(
        b'{"events":' + raw + b"}" if isinstance(raw, bytes) else '{"events":' + raw + "}"
    )
    events = root["events"]
    if set(root) != {"events"}:
        raise StreamError("invalid_polymarket_frame")
    if isinstance(events, dict):
        events = [events]
    if not isinstance(events, list) or not 1 <= len(events) <= 128:
        raise StreamError("invalid_polymarket_frame")
    if not all(isinstance(event, dict) for event in events):
        raise StreamError("invalid_polymarket_frame")
    return tuple(dict(event) for event in events)


async def run_polymarket_stream(
    *,
    token_id: Identifier,
    condition_id: Identifier,
    market: MarketKey,
    sibling_token_id: Identifier | None = None,
    duration_seconds: int = 30,
    continuous: bool = False,
    book_transport: PublicTransport | None = None,
    snapshot_refresh_seconds: int | None = None,
    connector: ConnectFactory = connect_readonly,
    on_quote: QuoteObserver = ignore_quote,
    on_source: SourceObserver = ignore_source,
    on_invalidate: InvalidationObserver = ignore_invalidation,
    clock: Callable[[], datetime] = utc_now,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> StreamResult:
    validate_duration(duration_seconds, continuous=continuous)
    if snapshot_refresh_seconds is not None and (
        type(snapshot_refresh_seconds) is not int
        or not 1 <= snapshot_refresh_seconds <= 60
        or book_transport is None
    ):
        raise StreamError("polymarket_snapshot_refresh_invalid")
    if (
        re.fullmatch(r"[0-9]{1,100}", token_id.value) is None
        or re.fullmatch(r"0x[a-fA-F0-9]{64}", condition_id.value) is None
    ):
        raise StreamError("invalid_polymarket_identity")
    if sibling_token_id is not None and (
        sibling_token_id == token_id
        or re.fullmatch(r"[0-9]{1,100}", sibling_token_id.value) is None
    ):
        raise StreamError("invalid_polymarket_identity")
    allowed_tokens = {token_id.value}
    if sibling_token_id is not None:
        allowed_tokens.add(sibling_token_id.value)
    deadline = time.monotonic() + duration_seconds
    connections = subscriptions = snapshots = updates = resyncs = failures = 0
    quotes = QuoteWindow(continuous=continuous)
    fault = None
    last_rest_read = float("-inf")
    while (
        time.monotonic() < deadline
        and (continuous or failures < 3)
        and (continuous or quotes.total < 10000)
        and (continuous or connections < 30)
    ):
        book: PolymarketBook | None = None
        refresh_required = False
        refresh_floor: datetime | None = None
        rest_barrier: datetime | None = None
        refresh_started: float | None = None
        try:
            async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                async with connector(POLYMARKET_WS_URL, {}) as ws:
                    connections += 1
                    await ws.send(
                        json.dumps(
                            {
                                "assets_ids": [token_id.value],
                                "type": "market",
                            }
                        )
                    )
                    heartbeat = time.monotonic() + 10
                    initial_deadline = time.monotonic() + 10
                    awaiting_pong = False
                    counted_subscription = False
                    next_refresh = time.monotonic() + (snapshot_refresh_seconds or 60)
                    while time.monotonic() < deadline and (continuous or quotes.total < 10000):
                        now = time.monotonic()
                        if (
                            snapshot_refresh_seconds is not None
                            and book is not None
                            and not refresh_required
                            and now >= next_refresh
                        ):
                            refresh_required = True
                            refresh_floor = book.timestamp
                            refresh_started = now
                            next_refresh = now + snapshot_refresh_seconds
                        if now >= heartbeat:
                            if awaiting_pong:
                                raise StreamError("polymarket_heartbeat_timeout")
                            await ws.send("PING")
                            awaiting_pong = True
                            heartbeat = now + 10
                        if refresh_required and now >= last_rest_read + 1:
                            if refresh_started is None or now - refresh_started >= 5:
                                raise StreamError("polymarket_recovery_snapshot_timeout")
                            assert book_transport is not None
                            last_rest_read = now
                            response = await asyncio.wait_for(
                                asyncio.to_thread(
                                    book_transport.get,
                                    PublicEndpoint.POLYMARKET_BOOK,
                                    token_id.value,
                                ),
                                timeout=4,
                            )
                            if response.status != 200:
                                raise StreamError("polymarket_snapshot_unavailable")
                            incoming = parse_book(response.body, expected_token_id=token_id)
                            observed = clock()
                            if incoming.market_id != condition_id:
                                raise StreamError("polymarket_condition_mismatch")
                            await commit_source(
                                on_source, "polymarket_rest", response.body, observed, connections
                            )
                            if refresh_floor is None or incoming.timestamp < refresh_floor:
                                # Reporting can lag the market stream briefly. Keep the book
                                # invalid and retry within the same bounded recovery window.
                                continue
                            if (
                                book is not None
                                and incoming.timestamp == book.timestamp
                                and (incoming.bids != book.bids or incoming.asks != book.asks)
                            ):
                                raise StreamError("polymarket_book_version_conflict")
                            quote = from_polymarket_book(
                                incoming, market=market, received_timestamp=observed
                            )
                            on_quote(quote, "snapshot")
                            quotes.append(quote)
                            snapshots += 1
                            if not counted_subscription:
                                subscriptions += 1
                                counted_subscription = True
                            book = incoming
                            rest_barrier = incoming.timestamp
                            refresh_required = False
                            refresh_started = None
                            fault = None
                        if book is None and now >= initial_deadline:
                            raise StreamError("polymarket_initial_snapshot_timeout")
                        try:
                            raw = await asyncio.wait_for(
                                ws.recv(),
                                timeout=max(
                                    0.001,
                                    min(
                                        heartbeat,
                                        initial_deadline if book is None else deadline,
                                        last_rest_read + 1 if refresh_required else deadline,
                                        next_refresh
                                        if snapshot_refresh_seconds is not None
                                        and book is not None
                                        and not refresh_required
                                        else deadline,
                                    )
                                    - now,
                                ),
                            )
                        except TimeoutError:
                            continue
                        if raw in ("PONG", b"PONG"):
                            if not awaiting_pong:
                                raise StreamError("polymarket_unsolicited_pong")
                            awaiting_pong = False
                            continue
                        for event in market_messages(raw):
                            if event.get("market") != condition_id.value:
                                raise StreamError("polymarket_condition_mismatch")
                            kind = event.get("event_type")
                            if kind == "book":
                                incoming = parse_book(json.dumps(event), expected_token_id=token_id)
                                observed = clock()
                                await commit_source(
                                    on_source,
                                    "polymarket_book",
                                    json.dumps(event),
                                    observed,
                                    connections,
                                )
                                # Frames buffered before an authoritative REST snapshot cannot
                                # roll the book back. Preserve their original source evidence.
                                if rest_barrier is not None and incoming.timestamp < rest_barrier:
                                    continue
                                if refresh_required and (
                                    refresh_floor is None or incoming.timestamp < refresh_floor
                                ):
                                    continue
                                if book is not None and incoming.timestamp < book.timestamp:
                                    resyncs += 1
                                    raise StreamError("polymarket_book_time_regressed")
                                if incoming == book and not refresh_required:
                                    continue
                                if (
                                    rest_barrier == incoming.timestamp
                                    and book is not None
                                    and incoming.bids == book.bids
                                    and incoming.asks == book.asks
                                    and incoming.book_hash == book.book_hash
                                    and not refresh_required
                                ):
                                    continue
                                if (
                                    book is not None
                                    and incoming.timestamp == book.timestamp
                                    and incoming != book
                                ):
                                    raise StreamError("polymarket_book_version_conflict")
                                quote = from_polymarket_book(
                                    incoming, market=market, received_timestamp=observed
                                )
                                on_quote(quote, "snapshot" if book is None else "update")
                                quotes.append(quote)
                                if book is None:
                                    snapshots += 1
                                else:
                                    updates += 1
                                book = incoming
                                refresh_required = False
                                refresh_started = None
                                if not counted_subscription:
                                    subscriptions += 1
                                    counted_subscription = True
                                fault = None
                            elif kind == "price_change":
                                changes = event.get("price_changes")
                                if not isinstance(changes, list) or not 1 <= len(changes) <= 10000:
                                    raise StreamError("invalid_polymarket_changes")
                                affects_token = False
                                for change in changes:
                                    if (
                                        not isinstance(change, dict)
                                        or change.get("asset_id") not in allowed_tokens
                                    ):
                                        raise StreamError("polymarket_token_mismatch")
                                    affects_token |= change.get("asset_id") == token_id.value
                                if not affects_token:
                                    continue
                                if continuous and book_transport is not None:
                                    await commit_source(
                                        on_source,
                                        "polymarket_hint",
                                        json.dumps(event),
                                        clock(),
                                        connections,
                                    )
                                resyncs += 1
                                if not continuous or book_transport is None:
                                    raise _Resnapshot("polymarket_depth_resnapshot_required")
                                hinted_at = _time(event.get("timestamp"))
                                refresh_floor = max(
                                    hinted_at,
                                    book.timestamp if book is not None else hinted_at,
                                    refresh_floor if refresh_floor is not None else hinted_at,
                                )
                                on_invalidate()
                                if not refresh_required:
                                    refresh_started = time.monotonic()
                                refresh_required = True
                            elif kind in ("tick_size_change", "market_resolved"):
                                resyncs += 1
                                raise _MarketChanged("polymarket_metadata_refresh_required")
                            elif kind == "best_bid_ask":
                                if event.get("asset_id") not in allowed_tokens:
                                    raise StreamError("polymarket_token_mismatch")
                                if event.get("asset_id") != token_id.value:
                                    continue
                                if continuous and book_transport is not None:
                                    await commit_source(
                                        on_source,
                                        "polymarket_hint",
                                        json.dumps(event),
                                        clock(),
                                        connections,
                                    )
                                resyncs += 1
                                if not continuous or book_transport is None:
                                    raise _Resnapshot("polymarket_depth_resnapshot_required")
                                hinted_at = _time(event.get("timestamp"))
                                refresh_floor = max(
                                    hinted_at,
                                    book.timestamp if book is not None else hinted_at,
                                    refresh_floor if refresh_floor is not None else hinted_at,
                                )
                                on_invalidate()
                                if not refresh_required:
                                    refresh_started = time.monotonic()
                                refresh_required = True
                            elif kind == "last_trade_price":
                                if event.get("asset_id") not in allowed_tokens:
                                    raise StreamError("polymarket_token_mismatch")
                                # A trade isn't a fresh executable book.
                            else:
                                raise StreamError("unexpected_polymarket_message")
        except _MarketChanged as exc:
            on_invalidate()
            failures += 1
            fault = str(exc)
            break
        except _Resnapshot as exc:
            on_invalidate()
            fault = str(exc)
            # Explicit rate bound for conservative snapshot-only recovery.
            await sleeper(min(1, max(0, deadline - time.monotonic())))
        except (TimeoutError, OSError, WebSocketException, ValueError, TypeError) as exc:
            on_invalidate()
            if time.monotonic() >= deadline:
                break
            failures += 1
            fault = (
                str(exc) if isinstance(exc, StreamError) else "polymarket_connection_unavailable"
            )
            await sleeper(min(2 ** min(failures - 1, 5), max(0, deadline - time.monotonic())))
    if not continuous and connections == 30 and time.monotonic() < deadline:
        fault = "polymarket_resnapshot_budget_exhausted"
    on_invalidate()
    return StreamResult(
        "polymarket",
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
