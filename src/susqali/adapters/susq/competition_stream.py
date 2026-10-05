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
CompetitionSourceObserver = Callable[[str, str | bytes, datetime, str, int], None]
_NORMAL_DRAIN_SECONDS = 30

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
        "competition_source_buffer_overflow",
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
    continuous: bool = False,
    connector: ConnectFactory = connect_readonly,
    session_loader: Callable[[ApiCredential], RealtimeSession] = mint_realtime_session,
    detail_loader: Callable[[str], TournamentMarketDetail] | None = None,
    on_book: BookObserver = lambda state, at: None,
    on_invalidate: MarketInvalidation = lambda identifier: None,
    on_source: CompetitionSourceObserver = lambda kind, raw, at, identifier, connection: None,
    clock: Callable[[], datetime] = utc_now,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    """Join bounded socket shards and bootstrap books through one read budget.

    Receiver/heartbeat tasks run while REST requests wait. Quiet markets are
    scheduled for REST reconciliation every two minutes, subject to the shared
    read budget; this is not a per-market two-minute latency guarantee. Trading
    callers still need a fresh authoritative book before submitting an order.
    Four concurrent REST reads share the budget. Transient failures receive at
    most three attempts per burst, then a minute of cooldown while stale. Schema
    failures stay disabled; an invalid market cannot stop unrelated REST recovery.
    Socket/message failures invalidate the shard. Continuous mode reconnects
    with bounded backoff and fresh REST bootstrap, and renews tokens before expiry.
    Neither mode grants financial authority.
    """
    # Whole-tournament bootstrap needs longer than a small-market pilot when
    # the shared read budget and transient failures delay hundreds of reads.
    validate_duration(duration_seconds, continuous=True)
    if type(continuous) is not bool or (not continuous and duration_seconds > 1800):
        raise StreamError("competition_duration_out_of_bounds")
    mux = TournamentMultiplexer(catalog, tournament_id)
    session = await asyncio.to_thread(session_loader, credential)
    if (session.expires_at - clock()).total_seconds() <= (
        60 if continuous else duration_seconds + 60
    ):
        raise StreamError("competition_token_near_expiry")
    transport = TournamentReadTransport(credential)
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
    connections = token_renewals = 0
    deadline = monotonic() + duration_seconds if continuous else 0
    shard_verified: dict[tuple[str, ...], bool] = {}
    session_lock = asyncio.Lock()

    async def current_session() -> RealtimeSession:
        nonlocal session, token_renewals
        async with session_lock:
            if (session.expires_at - clock()).total_seconds() <= 60:
                session = await asyncio.to_thread(session_loader, credential)
                if (session.expires_at - clock()).total_seconds() <= 60:
                    raise StreamError("competition_token_near_expiry")
                token_renewals += 1
            return session

    async def attempt(
        ids: tuple[str, ...], active_session: RealtimeSession, seconds: float, connection: int
    ) -> None:
        nonlocal updates
        joined: set[str] = set()
        generations = dict.fromkeys(ids, 0)
        refresh_at = dict.fromkeys(ids, 0.0)
        read_failures = dict.fromkeys(ids, 0)
        pending: dict[str, str] = {}
        heartbeat_ref: str | None = None
        windows: dict[str, BootstrapWindow] = {}
        pending_reads: set[asyncio.Task[TournamentMarketDetail]] = set()
        recording_failed = False
        broadcasts: asyncio.Queue[tuple[str, str | bytes, datetime, str, dict[str, object]]] = (
            asyncio.Queue(maxsize=256)
        )
        buffered_bytes = received = processed = 0
        committed = asyncio.Condition()
        pending_sources: set[asyncio.Task[None]] = set()
        overflow_frame: tuple[str, str | bytes, datetime, str] | None = None

        def source_completed(task: asyncio.Task[None]) -> None:
            nonlocal recording_failed
            pending_sources.discard(task)
            if not task.cancelled() and task.exception() is not None:
                recording_failed = True

        async def persist(kind: str, raw: str | bytes, at: datetime, identifier: str) -> None:
            task = asyncio.create_task(asyncio.to_thread(source, kind, raw, at, identifier))
            pending_sources.add(task)
            task.add_done_callback(source_completed)
            await asyncio.shield(task)

        def read_completed(task: asyncio.Task[TournamentMarketDetail]) -> None:
            nonlocal recording_failed
            pending_reads.discard(task)
            if not task.cancelled():
                error = task.exception()
                if (
                    type(error) is RuntimeError
                    and str(error) == "competition_source_recording_failed"
                ):
                    recording_failed = True

        def source(kind: str, raw: str | bytes, at: datetime, identifier: str) -> None:
            try:
                on_source(kind, raw, at, identifier, connection)
            except Exception:
                # Storage/observer failures must stop every shard, not be
                # misclassified as a recoverable venue/schema fault.
                raise RuntimeError("competition_source_recording_failed") from None

        def read_detail(identifier: str) -> TournamentMarketDetail:
            if detail_loader is not None:
                return detail_loader(identifier)
            return scoped_detail(
                transport,
                catalog.slug,
                identifier,
                mux.markets[identifier].title,
                on_source=lambda kind, raw, at, generation: source(kind, raw, at, identifier),
                clock=clock,
                connection=connection,
            )

        def invalidate(identifier: str) -> None:
            generations[identifier] += 1
            mux.invalidate_market(identifier)
            on_invalidate(identifier)

        attempt_deadline = asyncio.get_running_loop().time() + seconds
        try:
            # A normal observation deadline stops intake before draining the
            # accepted prefix. The additional bounded allowance is for drain,
            # not for receiving more market data.
            async with asyncio.timeout(seconds + _NORMAL_DRAIN_SECONDS):
                async with connector(active_session.websocket_url(), {}) as ws:
                    for identifier in ids:
                        await asyncio.to_thread(
                            source, "susq_connection", '{"state":"connected"}', clock(), identifier
                        )

                    async def subscribe() -> None:
                        for index, identifier in enumerate(ids, 1):
                            # Private joins perform server authorization. Bound
                            # outstanding work across every socket, rather than
                            # queueing the whole tournament before awaiting ACKs.
                            async with join_slots:
                                join = active_session.join(tournament_id, identifier)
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
                        nonlocal heartbeat_ref, received, buffered_bytes, overflow_frame
                        while True:
                            raw = await ws.recv()
                            received_at = clock()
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
                                if topic != active_session.join(tournament_id, identifier)["topic"]:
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
                            if topic != active_session.join(tournament_id, identifier)["topic"]:
                                raise StreamError("competition_topic_scope_mismatch")
                            size = len(raw.encode() if isinstance(raw, str) else raw)
                            kind = (
                                "susq_batch"
                                if payload.get("event") == "market_batch"
                                else "susq_control"
                            )
                            if broadcasts.full() or buffered_bytes + size > 1_048_576:
                                # Preserve the overflow frame, then halt this shard;
                                # do not keep receiving or silently drop accepted data.
                                overflow_frame = (kind, raw, received_at, identifier)
                                raise StreamError("competition_source_buffer_overflow")
                            broadcasts.put_nowait((kind, raw, received_at, identifier, payload))
                            buffered_bytes += size
                            received += 1

                    async def process() -> None:
                        nonlocal processed, updates, buffered_bytes
                        while True:
                            kind, raw, received_at, identifier, payload = await broadcasts.get()
                            await persist(kind, raw, received_at, identifier)
                            if identifier in windows:
                                windows[identifier].capture(
                                    payload,
                                    wire_bytes=len(raw.encode() if isinstance(raw, str) else raw),
                                )
                            topic = active_session.join(tournament_id, identifier)["topic"]
                            assert isinstance(topic, str)
                            state = mux.broadcast(topic, payload)
                            updates += 1
                            if state is None or state.resync_required or identifier in failed:
                                invalidate(identifier)
                            else:
                                on_book(state, received_at)
                            buffered_bytes -= len(raw.encode() if isinstance(raw, str) else raw)
                            processed += 1
                            async with committed:
                                committed.notify_all()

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
                                        read_task = asyncio.create_task(
                                            asyncio.to_thread(read_detail, identifier)
                                        )
                                        pending_reads.add(read_task)
                                        read_task.add_done_callback(read_completed)
                                        detail = await asyncio.shield(read_task)
                                    # REST cannot publish ahead of data already received
                                    # on the socket. Replay only durably committed batches.
                                    watermark = received
                                    async with committed:
                                        while processed < watermark:
                                            await committed.wait()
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
                                refresh_at[identifier] = monotonic() + 120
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
                            producers = (
                                group.create_task(subscribe()),
                                group.create_task(receive()),
                                group.create_task(refresh()),
                                group.create_task(heartbeat()),
                            )
                            processor = group.create_task(process())

                            async def finish() -> None:
                                await asyncio.sleep(
                                    max(0, attempt_deadline - asyncio.get_running_loop().time())
                                )
                                for task in producers:
                                    task.cancel()
                                await asyncio.gather(*producers, return_exceptions=True)
                                watermark = received
                                async with committed:
                                    while processed < watermark:
                                        await committed.wait()
                                processor.cancel()

                            group.create_task(finish())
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
            # A cancelled asyncio waiter does not stop its REST thread. Drain
            # source callbacks before disconnect completion or journal closure.
            if pending_reads:
                await asyncio.gather(*tuple(pending_reads), return_exceptions=True)
            if pending_sources:
                await asyncio.gather(*tuple(pending_sources), return_exceptions=True)
            if received != processed:
                failed.update(ids)
                faults["source_shutdown_unprocessed"] += 1
            # Retain accepted raw frames on cancellation/failure without publishing
            # further books from a connection that is no longer healthy.
            while not broadcasts.empty():
                kind, raw, received_at, identifier, _ = broadcasts.get_nowait()
                await persist(kind, raw, received_at, identifier)
            if overflow_frame is not None:
                await persist(*overflow_frame)
            shard_verified[ids] = all(
                identifier in mux.states
                and not mux.states[identifier].resync_required
                and identifier not in failed
                for identifier in ids
            )
            mux.invalidate_connection(ids)
            for identifier in ids:
                on_invalidate(identifier)
            for identifier in ids:
                await asyncio.to_thread(
                    source, "susq_connection", '{"state":"disconnected"}', clock(), identifier
                )
            if recording_failed:
                raise RuntimeError("competition_source_recording_failed") from None

    async def shard(ids: tuple[str, ...]) -> None:
        nonlocal connections
        failures = 0
        while True:
            remaining = deadline - monotonic() if continuous else float(duration_seconds)
            if remaining <= 0:
                return
            try:
                active_session = await current_session()
            except (ValueError, OSError):
                faults["token_renewal_unavailable"] += 1
                failed.update(ids)
            else:
                seconds = (
                    min(remaining, (active_session.expires_at - clock()).total_seconds() - 60)
                    if continuous
                    else duration_seconds
                )
                connections += 1
                await attempt(ids, active_session, seconds, connections)
            if not continuous or monotonic() >= deadline:
                return
            failures = failures + 1 if any(identifier in failed for identifier in ids) else 0
            await sleeper(min(60, 2 ** min(failures, 6), max(0, deadline - monotonic())))

    async with asyncio.TaskGroup() as group:
        for ids in mux.shards():
            group.create_task(shard(ids))
    return {
        "event": "competition_stream_probe_completed",
        "catalog_markets": len(catalog.markets),
        "socket_shards": len(mux.shards()),
        "connections": connections,
        "token_renewals": token_renewals,
        "continuous": continuous,
        "subscribed_markets": len(subscribed),
        "initialized_markets": len(initialized),
        "failed_market_ids": sorted(failed),
        "permanent_failed_market_ids": sorted(permanent_failed),
        "fault_counts": dict(sorted(faults.items())),
        "updates": updates,
        "rest_snapshots_superseded": superseded_rest_reads,
        "rest_snapshots_replayed": replayed_rest_reads,
        "rest_retry_cycles": retry_cycles,
        "initialization_complete": len(initialized) == len(catalog.markets)
        and not failed
        and len(shard_verified) == len(mux.shards())
        and all(shard_verified.values()),
        "mapping_approved": False,
        "order_submission_available": False,
        "shadow_ready": False,
    }
