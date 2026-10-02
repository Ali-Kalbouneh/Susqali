"""Bounded, shared-credential whole-tournament stream; no trading transport."""

import asyncio
import json
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime

from websockets.exceptions import WebSocketException

from susqali.adapters.public_http import PublicReadError
from susqali.adapters.streaming import (
    ConnectFactory,
    StreamError,
    connect_readonly,
    message_object,
    utc_now,
    validate_duration,
)
from susqali.adapters.susq.bootstrap import BootstrapWindow
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.http import TournamentReadTransport
from susqali.adapters.susq.multiplex import TournamentMultiplexer
from susqali.adapters.susq.readonly import TournamentMarketDetail
from susqali.adapters.susq.realtime import RealtimeSession, mint_realtime_session
from susqali.adapters.susq.stream import TournamentStreamState, scoped_detail
from susqali.operations.secrets import ApiCredential

BookObserver = Callable[[TournamentStreamState, datetime], None]
MarketInvalidation = Callable[[str], None]

_SOCKET_REASONS = frozenset(
    {
        "competition_subscription_timeout",
        "competition_subscription_rejected",
        "competition_reply_unexpected",
        "competition_reply_scope_mismatch",
        "competition_message_unexpected",
        "competition_message_before_subscription",
        "competition_topic_scope_mismatch",
        "competition_broadcast_invalid",
        "competition_heartbeat_unacknowledged",
    }
)


def _record_socket_reason(faults: Counter[str], exc: BaseException) -> None:
    """Retain fixed protocol labels only; never arbitrary exception messages."""
    if isinstance(exc, BaseExceptionGroup):
        for nested in exc.exceptions:
            _record_socket_reason(faults, nested)
    elif isinstance(exc, StreamError) and str(exc) in _SOCKET_REASONS:
        faults[str(exc)] += 1


async def run_competition_stream(
    credential: ApiCredential,
    catalog: TournamentCatalog,
    tournament_id: str,
    *,
    duration_seconds: int = 300,
    connector: ConnectFactory = connect_readonly,
    session_loader: Callable[[ApiCredential], RealtimeSession] = mint_realtime_session,
    detail_loader: Callable[[str], TournamentMarketDetail] | None = None,
    on_book: BookObserver = lambda state, at: None,
    on_invalidate: MarketInvalidation = lambda identifier: None,
    clock: Callable[[], datetime] = utc_now,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    """Join bounded socket shards and bootstrap books through one read budget.

    Receiver/heartbeat tasks run while REST requests wait. Quiet markets are
    refreshed every five minutes, not falsely marked fresh at receipt. Trading
    callers still need a fresh authoritative book before submitting an order.
    Four concurrent REST reads share the budget. Transient failures receive at
    most three attempts per burst, then a minute of cooldown while stale. Schema
    failures stay disabled; an invalid market cannot stop unrelated REST recovery.
    Socket/message failures invalidate the shard. This bounded probe has no
    reconnect promotion or financial authority.
    """
    # Whole-tournament bootstrap needs longer than a small-market pilot when
    # the shared read budget and transient failures delay hundreds of reads.
    validate_duration(duration_seconds, continuous=True)
    if duration_seconds > 1800:
        raise StreamError("competition_duration_out_of_bounds")
    mux = TournamentMultiplexer(catalog, tournament_id)
    session = await asyncio.to_thread(session_loader, credential)
    if (session.expires_at - clock()).total_seconds() <= duration_seconds + 60:
        raise StreamError("competition_token_near_expiry")
    transport = TournamentReadTransport(credential)
    read_detail = detail_loader or (
        lambda identifier: scoped_detail(
            transport, catalog.slug, identifier, mux.markets[identifier].title
        )
    )
    initialized: set[str] = set()
    subscribed: set[str] = set()
    failed: set[str] = set()
    permanent_failed: set[str] = set()
    faults: Counter[str] = Counter()
    read_slots = asyncio.Semaphore(4)
    join_slots = asyncio.Semaphore(4)
    updates = 0
    superseded_rest_reads = 0
    replayed_rest_reads = 0
    retry_cycles = 0

    async def shard(ids: tuple[str, ...]) -> None:
        nonlocal updates
        joined: set[str] = set()
        generations = dict.fromkeys(ids, 0)
        refresh_at = dict.fromkeys(ids, 0.0)
        read_failures = dict.fromkeys(ids, 0)
        pending: dict[str, str] = {}
        heartbeat_ref: str | None = None
        windows: dict[str, BootstrapWindow] = {}

        def invalidate(identifier: str) -> None:
            generations[identifier] += 1
            mux.invalidate_market(identifier)
            on_invalidate(identifier)

        try:
            async with asyncio.timeout(duration_seconds):
                async with connector(session.websocket_url(), {}) as ws:

                    async def subscribe() -> None:
                        for index, identifier in enumerate(ids, 1):
                            # Private joins perform server authorization. Bound
                            # outstanding work across every socket, rather than
                            # queueing the whole tournament before awaiting ACKs.
                            async with join_slots:
                                join = session.join(tournament_id, identifier)
                                join["ref"] = join["join_ref"] = str(index)
                                pending[str(index)] = identifier
                                await ws.send(json.dumps(join))
                                until = monotonic() + 30
                                while str(index) in pending and monotonic() < until:
                                    await sleeper(0.1)
                                if str(index) in pending:
                                    raise StreamError("competition_subscription_timeout")
                                await sleeper(0.1)

                    async def receive() -> None:
                        nonlocal heartbeat_ref, updates
                        while True:
                            raw = await ws.recv()
                            item = message_object(raw)
                            topic, ref, payload = (
                                item.get("topic"),
                                item.get("ref"),
                                item.get("payload"),
                            )
                            if item.get("event") == "phx_reply":
                                if not isinstance(payload, dict) or payload.get("status") != "ok":
                                    raise StreamError("competition_subscription_rejected")
                                if (
                                    heartbeat_ref is not None
                                    and topic == "phoenix"
                                    and ref == heartbeat_ref
                                ):
                                    heartbeat_ref = None
                                    continue
                                if not isinstance(ref, str) or ref not in pending:
                                    raise StreamError("competition_reply_unexpected")
                                identifier = pending[ref]
                                if topic != session.join(tournament_id, identifier)["topic"]:
                                    raise StreamError("competition_reply_scope_mismatch")
                                del pending[ref]
                                joined.add(identifier)
                                subscribed.add(identifier)
                                continue
                            if (
                                item.get("event") != "broadcast"
                                or not isinstance(topic, str)
                                or not isinstance(payload, dict)
                            ):
                                raise StreamError("competition_message_unexpected")
                            identifier = topic.rsplit(":", 1)[-1]
                            if identifier not in joined:
                                raise StreamError("competition_message_before_subscription")
                            if identifier in windows:
                                windows[identifier].capture(
                                    payload,
                                    wire_bytes=len(raw.encode() if isinstance(raw, str) else raw),
                                )
                            state = mux.broadcast(topic, payload)
                            updates += 1
                            if state is None or state.resync_required or identifier in failed:
                                invalidate(identifier)
                            else:
                                on_book(state, clock())

                    async def refresh() -> None:
                        nonlocal superseded_rest_reads, replayed_rest_reads, retry_cycles
                        while True:
                            for identifier in ids:
                                state = mux.states.get(identifier)
                                if (
                                    identifier in permanent_failed
                                    or identifier not in joined
                                    or (
                                        read_failures[identifier]
                                        and monotonic() < refresh_at[identifier]
                                    )
                                    or (
                                        state is not None
                                        and not state.resync_required
                                        and monotonic() < refresh_at[identifier]
                                    )
                                ):
                                    continue
                                generation = generations[identifier]
                                if read_failures[identifier] >= 3:
                                    # Three transient failures keep this market
                                    # stale for a minute, not for the whole run.
                                    read_failures[identifier] = 0
                                    retry_cycles += 1
                                window = BootstrapWindow(state.revision if state else None)
                                windows[identifier] = window
                                try:
                                    async with read_slots:
                                        detail = await asyncio.to_thread(read_detail, identifier)
                                    state = mux.snapshot(detail)
                                except (PublicReadError, OSError):
                                    invalidate(identifier)
                                    read_failures[identifier] += 1
                                    faults["rest_transport_unavailable"] += 1
                                    refresh_at[identifier] = monotonic() + 2 ** (
                                        read_failures[identifier] - 1
                                    )
                                    if read_failures[identifier] >= 3:
                                        failed.add(identifier)
                                        refresh_at[identifier] = monotonic() + 60
                                    continue
                                except ValueError:
                                    invalidate(identifier)
                                    faults["rest_schema_or_identity_invalid"] += 1
                                    failed.add(identifier)
                                    permanent_failed.add(identifier)
                                    continue
                                finally:
                                    windows.pop(identifier, None)
                                if generation != generations[identifier]:
                                    try:
                                        replayed = window.replay(state)
                                    except ValueError:
                                        faults["rest_schema_or_identity_invalid"] += 1
                                        failed.add(identifier)
                                        permanent_failed.add(identifier)
                                        mux.invalidate_market(identifier)
                                        continue
                                    if replayed is None:
                                        superseded_rest_reads += 1
                                        if window.overflow:
                                            faults["rest_stream_buffer_overflow"] += 1
                                        mux.invalidate_market(identifier)
                                        continue
                                    state = replayed
                                    mux.states[identifier] = state
                                    replayed_rest_reads += 1
                                read_failures[identifier] = 0
                                failed.discard(identifier)
                                initialized.add(identifier)
                                refresh_at[identifier] = monotonic() + 300
                                on_book(state, clock())
                            await sleeper(0.1)

                    async def heartbeat() -> None:
                        nonlocal heartbeat_ref
                        reference = len(ids)
                        while True:
                            await sleeper(20)
                            if heartbeat_ref is not None:
                                raise StreamError("competition_heartbeat_unacknowledged")
                            reference += 1
                            heartbeat_ref = str(reference)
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

                    try:
                        async with asyncio.TaskGroup() as group:
                            group.create_task(subscribe())
                            group.create_task(receive())
                            group.create_task(refresh())
                            group.create_task(heartbeat())
                    except* (ValueError, OSError, WebSocketException) as errors:
                        faults["socket_or_message_invalid"] += 1
                        _record_socket_reason(faults, errors)
                        failed.update(ids)
        except TimeoutError:
            pass
        except (ValueError, OSError, WebSocketException) as exc:
            faults["socket_unavailable"] += 1
            _record_socket_reason(faults, exc)
            failed.update(ids)
        finally:
            for identifier in ids:
                on_invalidate(identifier)

    async with asyncio.TaskGroup() as group:
        for ids in mux.shards():
            group.create_task(shard(ids))
    return {
        "event": "competition_stream_probe_completed",
        "catalog_markets": len(catalog.markets),
        "socket_shards": len(mux.shards()),
        "subscribed_markets": len(subscribed),
        "initialized_markets": len(initialized),
        "failed_market_ids": sorted(failed),
        "fault_counts": dict(sorted(faults.items())),
        "updates": updates,
        "rest_snapshots_superseded": superseded_rest_reads,
        "rest_snapshots_replayed": replayed_rest_reads,
        "rest_retry_cycles": retry_cycles,
        "initialization_complete": len(initialized) == len(catalog.markets)
        and not failed
        and all(not state.resync_required for state in mux.states.values()),
        "mapping_approved": False,
        "order_submission_available": False,
        "shadow_ready": False,
    }
