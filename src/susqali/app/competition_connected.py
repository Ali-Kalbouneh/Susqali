"""Whole-market Susquehanna capture plus explicit public-reference selections."""

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from uuid import uuid4

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.multi_stream import run_kalshi_multi_stream
from susqali.adapters.normalize import from_susq_market_detail
from susqali.adapters.streaming import StreamError, StreamResult, utc_now, validate_duration
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.competition_stream import run_competition_stream
from susqali.adapters.susq.stream import TournamentStreamState
from susqali.app.capture_rotation import CaptureRotation, Segment
from susqali.app.capture_rotation import InvalidationDelivery as _Invalidate
from susqali.app.competition_capture import CompetitionSourceCapture
from susqali.app.polymarket_stream import probe_polymarket_stream
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import MarketKey, Venue
from susqali.operations.capture_markets import CaptureMarket
from susqali.operations.competition_markets import CompetitionMarket, competition_coverage
from susqali.operations.research_config import ResearchConfig
from susqali.operations.secrets import ApiCredential
from susqali.storage.capture_context import CaptureProvenance
from susqali.storage.live import QuoteDelivery as _Quote


@dataclass(frozen=True, slots=True)
class _Tick:
    at: datetime


@dataclass(frozen=True, slots=True)
class _Stop:
    pass


async def capture_competition_connected(
    directory: Path,
    duration_seconds: int,
    watchlist: tuple[CompetitionMarket, ...],
    references: tuple[CaptureMarket, ...],
    catalog: TournamentCatalog,
    tournament_id: str,
    research: ResearchConfig,
    kalshi: KalshiCredentials,
    susq: ApiCredential,
    *,
    code_revision: str,
    on_state: Callable[[CanonicalMarketState], None] = lambda state: None,
    on_fault: Callable[[], None] = lambda: None,
    polymarket_snapshot_refresh_seconds: int | None = None,
) -> dict[str, object]:
    """One durable canonical writer; all Susquehanna reads share the same budget.

    Source commits precede publication to the canonical writer. Reference scope
    stays explicit; monitoring the tournament does not approve its mappings.
    Existing paired source/canonical archives retain their verified replay path.
    """
    validate_duration(duration_seconds, continuous=True)
    coverage = competition_coverage(catalog, watchlist)
    if (
        not coverage["catalog_matches_registry"]
        or re.fullmatch(r"[a-f0-9]{40}", code_revision) is None
        or not watchlist
        or not references
        or len({item.susq_market_id for item in references}) != len(references)
    ):
        raise StreamError("competition_capture_scope_invalid")
    expected = {item.susq_market_id: item for item in watchlist}
    if any(
        item.susq_market_id not in expected
        or item.market != expected[item.susq_market_id].market
        or item.registry_sha256 != watchlist[0].registry_sha256
        for item in references
    ):
        raise StreamError("competition_reference_scope_invalid")
    provenance = CaptureProvenance(
        code_revision,
        watchlist[0].registry_sha256,
        tournament_id,
        tuple(item.susq_market_id for item in references),
    )
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    CompetitionSourceCapture._metadata(
        directory / f"run-{uuid4().hex}.json",
        {
            "schema_version": 1,
            **provenance.public_summary(),
            "research_config_hash": research.config_hash,
            "order_submission_available": False,
        },
    )
    rotation = CaptureRotation(directory, research, provenance=provenance)
    rotation.markets.update(item.market for item in references)
    # Allow a full-tournament disconnect/reconnect burst without dropping
    # durable inputs. This stays bounded; stale queued quotes gain no freshness.
    capacity = min(1024, max(256, 4 * len(watchlist) + 2 * len(references)))
    queue: asyncio.Queue[_Quote | _Invalidate | _Tick | _Stop] = asyncio.Queue(maxsize=capacity)
    finishing: asyncio.Queue[Segment | None] = asyncio.Queue(maxsize=2)
    state = CanonicalMarketState()
    invalidated: set[tuple[MarketKey, Venue]] = set()
    source_bytes = 0
    done = asyncio.Event()
    segment_count = event_count = source_count = 0
    chain = "0" * 64
    stream_report: dict[str, object] = {}
    reference_tasks: list[asyncio.Task[StreamResult]] = []

    def enqueue(item: _Quote | _Invalidate | _Tick | _Stop) -> None:
        if isinstance(item, _Invalidate) and (item.market, item.venue) in invalidated:
            # Raw source callbacks already committed every hint. Until a new
            # quote is queued, repeated hints describe the same stale state.
            return
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            on_fault()
            raise RuntimeError("competition_capture_writer_overloaded") from None
        if isinstance(item, _Quote):
            invalidated.discard((item.quote.market, item.quote.venue))
        elif isinstance(item, _Invalidate):
            invalidated.add((item.market, item.venue))

    def record_source(
        kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int
    ) -> None:
        nonlocal source_bytes
        try:
            with rotation.lock:
                rotation.source_scoped(kind, raw, at, identifier, connection)
                source_bytes += len(raw.encode() if isinstance(raw, str) else raw)
        except Exception:
            on_fault()
            raise RuntimeError("competition_capture_source_failed") from None

    def record_reference_source(
        kind: str, raw: str | bytes, at: datetime, connection: int, market: MarketKey
    ) -> None:
        nonlocal source_bytes
        try:
            with rotation.lock:
                rotation.source(kind, raw, at, connection, market)
                source_bytes += len(raw.encode() if isinstance(raw, str) else raw)
        except Exception:
            on_fault()
            raise RuntimeError("competition_capture_source_failed") from None

    def book(current: TournamentStreamState, at: datetime) -> None:
        identifier = current.detail.market_id.value
        item = expected[identifier]
        if item.market is None:
            return  # Its exact source evidence is still retained.
        yes = tuple(exchange for exchange in current.detail.exchanges if exchange.option == "YES")
        if current.resync_required or len(yes) != 1:
            raise StreamError("competition_canonical_book_invalid")
        enqueue(
            _Quote(
                from_susq_market_detail(
                    current.detail,
                    exchange_id=yes[0].exchange_id,
                    expected_option="YES",
                    market=item.market,
                    observed_at=at,
                ),
                "snapshot",
            )
        )

    def invalidate(identifier: str) -> None:
        market = expected[identifier].market
        if market is not None:
            enqueue(_Invalidate(market, Venue.SUSQ, utc_now()))

    def reference_invalidation(market: MarketKey, venue: Venue) -> Callable[[], None]:
        def action() -> None:
            enqueue(_Invalidate(market, venue, utc_now()))

        return action

    async def write[T, **P](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        return await asyncio.get_running_loop().run_in_executor(
            durable_worker, partial(function, *args, **kwargs)
        )

    async def complete(segment: Segment) -> None:
        nonlocal segment_count, event_count, source_count, chain
        summary = await asyncio.get_running_loop().run_in_executor(
            archive_worker, partial(rotation.finish, segment, utc_now())
        )
        segment_count += 1
        event_count += int(str(summary["events"]))
        source_count += int(str(summary["source_records"]))
        chain = hashlib.sha256(
            chain.encode() + json.dumps(summary, sort_keys=True).encode()
        ).hexdigest()
        if segment_count > 10000:
            raise StreamError("competition_capture_segment_limit")

    async def finalize() -> None:
        try:
            while True:
                segment = await finishing.get()
                try:
                    if segment is None:
                        break
                    await complete(segment)
                finally:
                    finishing.task_done()
        except Exception:
            on_fault()
            raise

    def finish_later(segment: Segment) -> None:
        try:
            finishing.put_nowait(segment)
        except asyncio.QueueFull:
            on_fault()
            raise RuntimeError("competition_capture_archive_overloaded") from None

    def rotate() -> Segment:
        nonlocal source_bytes
        with rotation.lock:
            old = rotation.rotate(utc_now())
            source_bytes = 0
            return old

    async def writer() -> None:
        nonlocal state
        next_rotation = time.monotonic() + 60
        pending: _Tick | _Stop | None = None

        try:
            while True:
                if pending is None:
                    item = await queue.get()
                else:
                    item, pending = pending, None
                acknowledgements = 1
                try:
                    if isinstance(item, _Stop):
                        break
                    if isinstance(item, (_Quote, _Invalidate)):
                        batch: list[_Quote | _Invalidate] = [item]
                        while len(batch) < 128:
                            try:
                                following = queue.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                            if isinstance(following, (_Tick, _Stop)):
                                pending = following
                                break
                            batch.append(following)
                        acknowledgements = len(batch)
                        await write(rotation.deliver_many, tuple(batch))
                        for delivery in batch:
                            if isinstance(delivery, _Quote):
                                state = (
                                    state.accept_update(delivery.quote)
                                    if delivery.kind == "update"
                                    else state.accept_snapshot(delivery.quote)
                                )
                            else:
                                for stream in state.streams:
                                    if (
                                        stream.market == delivery.market
                                        and stream.key.venue == delivery.venue
                                    ):
                                        state = state.invalidate_stream(
                                            delivery.venue, stream.key.venue_market_id
                                        )
                            on_state(state)
                    else:
                        await write(rotation.evaluate, item.at)
                    if (
                        time.monotonic() >= next_rotation
                        or rotation.current.sink.count >= 8000
                        or source_bytes >= 5_000_000
                    ):
                        finish_later(await write(rotate))
                        next_rotation = time.monotonic() + 60
                finally:
                    for _ in range(acknowledgements):
                        queue.task_done()
            # A source/control-only tail still archives with a genuine blocked
            # evaluation of the known reference markets, rather than dropping
            # its source records because no new quote arrived after rotation.
            await write(rotation.evaluate, utc_now())
            await finishing.put(rotation.current)
            await finishing.put(None)
        finally:
            on_fault()
            on_state(CanonicalMarketState())

    async def ticks() -> None:
        while not done.is_set():
            try:
                await asyncio.wait_for(done.wait(), timeout=1)
            except TimeoutError:
                enqueue(_Tick(utc_now()))

    # Network reads may occupy the default executor for their entire timeout.
    # Durable publication and immutable archive verification must still progress.
    with (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="canonical-writer") as durable_worker,
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="capture-archive") as archive_worker,
    ):
        async with asyncio.TaskGroup() as group:
            group.create_task(finalize())
            group.create_task(writer())
            tick_task = group.create_task(ticks())
            async with asyncio.TaskGroup() as feeds:
                competition_task = feeds.create_task(
                    run_competition_stream(
                        susq,
                        catalog,
                        tournament_id,
                        duration_seconds=duration_seconds,
                        continuous=True,
                        on_source=record_source,
                        on_book=book,
                        on_invalidate=invalidate,
                    )
                )

                def source_for_market(
                    market: MarketKey,
                ) -> Callable[[str, str | bytes, datetime, int], None]:
                    return lambda kind, raw, at, connection: record_reference_source(
                        kind, raw, at, connection, market
                    )

                for offset in range(0, len(references), 50):
                    selection = references[offset : offset + 50]
                    reference_tasks.append(
                        feeds.create_task(
                            run_kalshi_multi_stream(
                                kalshi,
                                markets=tuple(
                                    (item.kalshi_ticker, item.market) for item in selection
                                ),
                                duration_seconds=duration_seconds,
                                continuous=True,
                                on_quote=lambda quote, kind: enqueue(_Quote(quote, kind)),
                                source_for_market=source_for_market,
                                on_invalidate=lambda market: reference_invalidation(
                                    market, Venue.KALSHI
                                )(),
                            )
                        )
                    )

                for selected in references:

                    def reference_source(
                        kind: str,
                        raw: str | bytes,
                        at: datetime,
                        connection: int,
                        market: MarketKey = selected.market,
                    ) -> None:
                        record_reference_source(kind, raw, at, connection, market)

                    reference_tasks.extend(
                        (
                            feeds.create_task(
                                probe_polymarket_stream(
                                    market_id=selected.polymarket_id,
                                    expected_title=selected.polymarket_title,
                                    market=selected.market,
                                    duration_seconds=duration_seconds,
                                    continuous=True,
                                    snapshot_refresh_seconds=polymarket_snapshot_refresh_seconds,
                                    on_quote=lambda quote, kind: enqueue(_Quote(quote, kind)),
                                    on_source=reference_source,
                                    on_invalidate=reference_invalidation(
                                        selected.market, Venue.POLYMARKET
                                    ),
                                )
                            ),
                        )
                    )
            stream_report = competition_task.result()
            done.set()
            await tick_task
            await queue.join()
            enqueue(_Stop())
    return {
        "event": "competition_capture_completed",
        "competition_markets": len(watchlist),
        "reference_markets": len(references),
        "canonical_identity_unavailable": sorted(
            item.susq_market_id for item in watchlist if item.market is None
        ),
        "segments": segment_count,
        "events": event_count,
        "source_records": source_count,
        "result_sha256": chain,
        "competition_stream": stream_report,
        "reference_streams": [task.result().summary() for task in reference_tasks],
        "order_submission_available": False,
        "mapping_approved": False,
        "shadow_ready": False,
    }
