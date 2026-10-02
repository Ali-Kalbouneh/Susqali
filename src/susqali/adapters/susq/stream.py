"""Private tournament market stream with authoritative resync and periodic refresh."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime

from websockets.exceptions import WebSocketException

from susqali.adapters.normalize import from_susq_market_detail
from susqali.adapters.streaming import (
    ConnectFactory,
    InvalidationObserver,
    QuoteObserver,
    QuoteWindow,
    SourceObserver,
    StreamError,
    StreamResult,
    connect_readonly,
    ignore_invalidation,
    ignore_quote,
    ignore_source,
    message_object,
    utc_now,
    validate_duration,
)
from susqali.adapters.susq.http import TournamentEndpoint, TournamentReadTransport
from susqali.adapters.susq.readonly import (
    TournamentMarketDetail,
    _book_levels,
    _book_version,
    parse_tournament_market_detail,
)
from susqali.adapters.susq.realtime import (
    RealtimeSession,
    mint_realtime_session,
    tournament_identity,
)
from susqali.domain.values import MarketKey, utc
from susqali.operations.secrets import ApiCredential


@dataclass(frozen=True, slots=True)
class TournamentStreamState:
    detail: TournamentMarketDetail
    tournament_id: str
    revision: int | None = None
    resync_required: bool = False

    def accept_rest(self, detail: TournamentMarketDetail) -> TournamentStreamState:
        if detail.market_id != self.detail.market_id or detail.title != self.detail.title:
            raise StreamError("rest_snapshot_identity_mismatch")
        current = {e.exchange_id: e for e in self.detail.exchanges}
        if set(current) != {e.exchange_id for e in detail.exchanges}:
            raise StreamError("rest_snapshot_exchange_mismatch")
        exchanges = []
        for exchange in detail.exchanges:
            previous = current[exchange.exchange_id]
            if previous.option != exchange.option:
                raise StreamError("rest_snapshot_outcome_mismatch")
            if (
                previous.as_of
                and exchange.as_of
                and (previous.as_of.sequence, previous.as_of.at)
                > (exchange.as_of.sequence, exchange.as_of.at)
            ):
                exchange = previous
            exchanges.append(exchange)
        return replace(
            self, detail=replace(detail, exchanges=tuple(exchanges)), resync_required=False
        )

    def accept_batch(self, payload: dict[str, object]) -> TournamentStreamState:
        """Apply newer full books even on duplicate revisions; gaps invalidate."""
        delivery = payload.get("delivery")
        if not isinstance(delivery, dict):
            raise StreamError("missing_delivery_revision")
        revision, previous = delivery.get("revision"), delivery.get("previousRevision")
        if type(revision) is not int or type(previous) is not int or not 0 <= previous <= revision:
            raise StreamError("invalid_delivery_revision")
        compact = payload.get("resyncRequired", False)
        if type(compact) is not bool:
            raise StreamError("invalid_resync_flag")
        books = payload.get("books", [])
        if not isinstance(books, list) or len(books) > 1000:
            raise StreamError("invalid_stream_books")
        exchanges = {exchange.exchange_id.value: exchange for exchange in self.detail.exchanges}
        seen: set[str] = set()
        for item in books:
            if not isinstance(item, dict) or set(item) != {
                "exchangeId",
                "asOf",
                "nextExpiryAt",
                "bids",
                "asks",
            }:
                raise StreamError("invalid_stream_book_fields")
            identifier = item["exchangeId"]
            if type(identifier) is not int or identifier < 0:
                raise StreamError("invalid_stream_exchange")
            key = str(identifier)
            if key not in exchanges or key in seen:
                raise StreamError("unexpected_stream_exchange")
            seen.add(key)
            version = _book_version(item["asOf"])
            if version is None:
                raise StreamError("unversioned_stream_book")
            expiry = item["nextExpiryAt"]
            if expiry is not None:
                if not isinstance(expiry, str):
                    raise StreamError("invalid_book_expiry")
                utc(datetime.fromisoformat(expiry.replace("Z", "+00:00")))
                # Any expiry requires a REST read before relying on this book.
                compact = True
            old = exchanges[key]
            if old.as_of is not None and (version.sequence, version.at) <= (
                old.as_of.sequence,
                old.as_of.at,
            ):
                continue
            bids, asks = _book_levels(item["bids"]), _book_levels(item["asks"])
            best_bid = max((level.price for level in bids), default=None)
            best_ask = min((level.price for level in asks), default=None)
            if best_bid is not None and best_ask is not None and best_bid >= best_ask:
                raise StreamError("crossed_stream_book")
            exchanges[key] = replace(
                old, bids=bids, asks=asks, best_bid=best_bid, best_ask=best_ask, as_of=version
            )
        if not compact and (self.revision is None or revision > self.revision):
            for field in ("trades", "bookDirty", "marketSettled"):
                items = payload.get(field)
                if not isinstance(items, list) or len(items) > 10000:
                    raise StreamError("incomplete_market_batch")
                for item in items:
                    if (
                        not isinstance(item, dict)
                        or str(item.get("marketId")) != self.detail.market_id.value
                        or item.get("tournamentId") != self.tournament_id
                    ):
                        raise StreamError("market_batch_scope_mismatch")
                    if field == "trades" and item.get("sequence") is None:
                        compact = True
                    if field == "marketSettled":
                        compact = True
        gap = self.revision is not None and previous > self.revision
        return replace(
            self,
            detail=replace(
                self.detail,
                exchanges=tuple(exchanges[e.exchange_id.value] for e in self.detail.exchanges),
            ),
            revision=max(self.revision or 0, revision),
            resync_required=self.resync_required or compact or gap,
        )


def scoped_detail(
    transport: TournamentReadTransport,
    slug: str,
    market_id: str,
    expected_title: str,
    *,
    on_source: SourceObserver = ignore_source,
    clock: Callable[[], datetime] = utc_now,
    connection: int = 1,
) -> TournamentMarketDetail:
    response = transport.get(TournamentEndpoint.MARKET_DETAIL, slug, market_id)
    if response.status != 200:
        raise StreamError("susq_snapshot_unavailable")
    detail = parse_tournament_market_detail(response.body)
    if detail.market_id.value != market_id or detail.title != expected_title:
        raise StreamError("susq_market_identity_mismatch")
    on_source("susq_rest", response.body, clock(), connection)
    return detail


async def run_susq_stream(
    credential: ApiCredential,
    *,
    slug: str,
    market_id: str,
    expected_title: str,
    market: MarketKey,
    duration_seconds: int = 30,
    continuous: bool = False,
    connector: ConnectFactory = connect_readonly,
    on_quote: QuoteObserver = ignore_quote,
    on_source: SourceObserver = ignore_source,
    on_invalidate: InvalidationObserver = ignore_invalidation,
    clock: Callable[[], datetime] = utc_now,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    session_loader: Callable[[ApiCredential], RealtimeSession] = mint_realtime_session,
    identity_loader: Callable[[ApiCredential, str], str] = tournament_identity,
    detail_loader: Callable[[], TournamentMarketDetail] | None = None,
) -> StreamResult:
    validate_duration(duration_seconds, continuous=continuous)
    transport = TournamentReadTransport(credential)
    read_detail = detail_loader or (
        lambda: scoped_detail(
            transport,
            slug,
            market_id,
            expected_title,
            on_source=on_source,
            clock=clock,
            connection=max(1, connections),
        )
    )
    deadline = time.monotonic() + duration_seconds
    connections = subscriptions = snapshots = updates = resyncs = failures = 0
    quotes = QuoteWindow(continuous=continuous)
    fault = None
    while (
        time.monotonic() < deadline
        and (continuous or failures < 3)
        and (continuous or quotes.total < 10000)
    ):
        try:
            async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                session = await asyncio.to_thread(session_loader, credential)
                lifetime = (session.expires_at - clock()).total_seconds()
                if lifetime <= (60 if continuous else duration_seconds):
                    raise StreamError("realtime_token_near_expiry")
                renew_at = time.monotonic() + lifetime - 60
                tournament_id = await asyncio.to_thread(identity_loader, credential, slug)
                join = session.join(tournament_id, market_id)
                async with connector(session.websocket_url(), {}) as ws:
                    connections += 1
                    await ws.send(json.dumps(join))
                    reply = message_object(await asyncio.wait_for(ws.recv(), 10))
                    payload = reply.get("payload")
                    if (
                        reply.get("event") != "phx_reply"
                        or reply.get("ref") != "1"
                        or reply.get("topic") != join["topic"]
                        or not isinstance(payload, dict)
                        or payload.get("status") != "ok"
                    ):
                        raise StreamError("susq_subscription_rejected")
                    subscriptions += 1
                    state = TournamentStreamState(
                        await asyncio.to_thread(read_detail), tournament_id
                    )
                    refresh_at = heartbeat_at = time.monotonic()
                    heartbeat_ref: str | None = None
                    ref = 1
                    while time.monotonic() < deadline and (continuous or quotes.total < 10000):
                        if continuous and time.monotonic() >= renew_at:
                            on_invalidate()
                            break
                        if time.monotonic() >= refresh_at or state.resync_required:
                            if state.resync_required:
                                on_invalidate()
                                resyncs += 1
                            detail = await asyncio.to_thread(read_detail)
                            state = state.accept_rest(detail)
                            detail = state.detail
                            observed = clock()
                            for exchange in detail.exchanges:
                                if exchange.option == "YES":
                                    captured = from_susq_market_detail(
                                        detail,
                                        exchange_id=exchange.exchange_id,
                                        expected_option="YES",
                                        market=market,
                                        observed_at=observed,
                                    )
                                    quotes.append(captured)
                                    on_quote(captured, "snapshot")
                            snapshots += 1
                            refresh_at = time.monotonic() + 5
                            fault = None
                        if time.monotonic() >= heartbeat_at:
                            if heartbeat_ref is not None:
                                raise StreamError("susq_heartbeat_unacknowledged")
                            ref += 1
                            heartbeat_ref = str(ref)
                            await ws.send(
                                json.dumps(
                                    {
                                        "topic": "phoenix",
                                        "event": "heartbeat",
                                        "payload": {},
                                        "ref": heartbeat_ref,
                                    }
                                )
                            )
                            heartbeat_at = time.monotonic() + 20
                        try:
                            raw = await asyncio.wait_for(
                                ws.recv(),
                                timeout=max(
                                    0.001, min(refresh_at, heartbeat_at) - time.monotonic()
                                ),
                            )
                        except TimeoutError:
                            continue
                        item = message_object(raw)
                        if (
                            item.get("event") == "phx_reply"
                            and item.get("topic") == "phoenix"
                            and item.get("ref") == heartbeat_ref
                        ):
                            data = item.get("payload")
                            if not isinstance(data, dict) or data.get("status") != "ok":
                                raise StreamError("susq_heartbeat_rejected")
                            heartbeat_ref = None
                            continue
                        if item.get("event") != "broadcast" or item.get("topic") != join["topic"]:
                            raise StreamError("unexpected_susq_message")
                        broadcast = item.get("payload")
                        if not isinstance(broadcast, dict):
                            raise StreamError("invalid_susq_broadcast")
                        if broadcast.get("event") in ("book_dirty", "market_settled"):
                            on_invalidate()
                            state = replace(state, resync_required=True)
                            continue
                        if broadcast.get("event") != "market_batch" or not isinstance(
                            broadcast.get("payload"), dict
                        ):
                            raise StreamError("unexpected_susq_broadcast")
                        state = state.accept_batch(broadcast["payload"])
                        on_source("susq_batch", raw, clock(), connections)
                        updates += 1
                        if not state.resync_required:
                            for exchange in state.detail.exchanges:
                                if exchange.option == "YES":
                                    captured = from_susq_market_detail(
                                        state.detail,
                                        exchange_id=exchange.exchange_id,
                                        expected_option="YES",
                                        market=market,
                                        observed_at=clock(),
                                    )
                                    quotes.append(captured)
                                    on_quote(captured, "snapshot")
        except (TimeoutError, OSError, WebSocketException, ValueError) as exc:
            on_invalidate()
            if time.monotonic() >= deadline:
                break
            failures += 1
            fault = str(exc) if isinstance(exc, StreamError) else "susq_connection_unavailable"
            await sleeper(min(2 ** min(failures - 1, 5), max(0, deadline - time.monotonic())))
    on_invalidate()
    return StreamResult(
        "susq",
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
