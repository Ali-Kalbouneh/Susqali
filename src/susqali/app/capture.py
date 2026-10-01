"""Supervised bounded read-only capture with durable journals and replayable gaps."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from pathlib import Path
from uuid import uuid4

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.stream import run_kalshi_stream
from susqali.adapters.streaming import (
    InvalidationObserver,
    QuoteObserver,
    SourceObserver,
    StreamError,
    StreamResult,
    utc_now,
)
from susqali.adapters.susq.stream import run_susq_stream
from susqali.app.captured_shadow import replay_captured
from susqali.app.polymarket_stream import probe_polymarket_stream
from susqali.domain.events import MarketDataQuote
from susqali.domain.values import Identifier, MarketKey, Venue
from susqali.operations.capture_markets import CaptureMarket, load_capture_markets
from susqali.operations.health import write_health
from susqali.operations.research_config import load_research_config
from susqali.operations.secrets import load_aws_api_credential, load_aws_secret_text
from susqali.storage.live import JournalSink, LiveJournal
from susqali.storage.source import SourceJournal


async def capture_live(
    *,
    directory: Path,
    duration_seconds: int,
    secret_name: str,
    profile: str | None,
    region: str,
    policy_path: Path = Path("config/research.toml"),
    market_ids: tuple[str, ...] = ("318",),
) -> dict[str, object]:
    if type(duration_seconds) is not int or not 1 <= duration_seconds <= 86400:
        raise StreamError("capture_duration_invalid")
    watchlist = load_capture_markets(market_ids)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    research = load_research_config(policy_path)
    key_id = await asyncio.to_thread(
        load_aws_secret_text,
        secret_name=secret_name,
        profile=profile,
        region=region,
        field_name="Kalshi_API_KEY_ID",
    )
    pem = await asyncio.to_thread(
        load_aws_secret_text,
        secret_name=secret_name,
        profile=profile,
        region=region,
        field_name="Kalshi_API_PRIVATE_KEY",
    )
    kalshi = KalshiCredentials.from_pem(key_id, pem)
    del key_id, pem
    susq = await asyncio.to_thread(
        load_aws_api_credential,
        secret_name=secret_name,
        profile=profile,
        region=region,
        field_name="Susquehanna_API_KEY_ID",
    )
    summaries: list[dict[str, object]] = []
    remaining = duration_seconds
    while remaining:
        if shutil.disk_usage(directory).free < 1_000_000_000:
            raise StreamError("capture_disk_reserve_exhausted")
        interval = min(60, remaining)
        token = uuid4().hex
        journal = LiveJournal(directory / f"capture-{token}.sqlite3")
        source = SourceJournal(directory / f"source-{token}.sqlite3")
        sink = JournalSink(journal, token)
        observed_markets: set[MarketKey] = set()

        def observers(
            item: CaptureMarket,
            sink: JournalSink = sink,
            observed_markets: set[MarketKey] = observed_markets,
        ) -> tuple[QuoteObserver, InvalidationObserver, InvalidationObserver, InvalidationObserver]:
            identities: dict[Venue, Identifier] = {}

            def observe_quote(quote: MarketDataQuote, kind: str) -> None:
                if quote.market != item.market:
                    raise StreamError("capture_market_conflict")
                identities[quote.venue] = quote.venue_market_id
                sink.quote(quote, kind)
                observed_markets.add(quote.market)

            def invalidate(venue: Venue) -> None:
                if venue in identities:
                    sink.invalidate(venue, identities[venue], item.market, utc_now())

            return (
                observe_quote,
                lambda: invalidate(Venue.KALSHI),
                lambda: invalidate(Venue.SUSQ),
                lambda: invalidate(Venue.POLYMARKET),
            )

        def source_observer(item: CaptureMarket, source: SourceJournal = source) -> SourceObserver:
            return lambda kind, raw, at, connection: source.append(
                kind, raw, at, item.market, connection
            )

        tasks: list[asyncio.Task[StreamResult]] = []

        async def evaluate_while_open(
            tasks: list[asyncio.Task[StreamResult]] = tasks,
            sink: JournalSink = sink,
            observed_markets: set[MarketKey] = observed_markets,
        ) -> None:
            # Use the real evaluation clock without changing source/receipt times.
            while any(not task.done() for task in tasks):
                await asyncio.sleep(1)
                if any(not task.done() for task in tasks):
                    for observed in sorted(observed_markets, key=lambda m: m.stable_key()):
                        sink.evaluate(observed, utc_now())

        # TaskGroup cancels every feed on a storage/config failure.
        async with asyncio.TaskGroup() as group:
            for item in watchlist:
                record, invalidate_k, invalidate_s, invalidate_p = observers(item)
                tasks.extend(
                    (
                        group.create_task(
                            run_kalshi_stream(
                                kalshi,
                                ticker=item.kalshi_ticker,
                                market=item.market,
                                duration_seconds=interval,
                                on_quote=record,
                                on_source=source_observer(item),
                                on_invalidate=invalidate_k,
                            )
                        ),
                        group.create_task(
                            run_susq_stream(
                                susq,
                                slug="midterm-elections",
                                market_id=item.susq_market_id,
                                expected_title=item.susq_title,
                                market=item.market,
                                duration_seconds=interval,
                                on_quote=record,
                                on_source=source_observer(item),
                                on_invalidate=invalidate_s,
                            )
                        ),
                        group.create_task(
                            probe_polymarket_stream(
                                market_id=item.polymarket_id,
                                expected_title=item.polymarket_title,
                                market=item.market,
                                duration_seconds=interval,
                                on_quote=record,
                                on_source=source_observer(item),
                                on_invalidate=invalidate_p,
                            )
                        ),
                    )
                )
            group.create_task(evaluate_while_open())
        source_count, source_chain = source.verify()
        count, chain = journal.verify()
        export_hash = journal.export(directory / f"capture-{token}.jsonl")
        backup_hash = journal.backup(directory / f"backup-{token}.sqlite3")
        replay = replay_captured(journal.events(), research)
        restored = LiveJournal(directory / f"backup-{token}.sqlite3")
        if replay.digest() != replay_captured(restored.events(), research).digest():
            raise StreamError("capture_replay_conflict")
        summaries.append(
            {
                "segment": token,
                "events": count,
                "source_records": source_count,
                "source_chain_sha256": source_chain,
                "source_batch_coverage_complete": False,
                "chain_sha256": chain,
                "export_sha256": export_hash,
                "backup_sha256": backup_hash,
                "blocked_shadow_sha256": replay.digest(),
                "shadow_decisions": len(replay.decisions),
                "replay_identical": True,
                "hypothetical_account": True,
                "streams": [v.result().summary() for v in tasks],
            }
        )
        write_health(directory, at=utc_now(), events=count, segment=token)
        remaining -= interval
    digest = hashlib.sha256(json.dumps(summaries, sort_keys=True).encode()).hexdigest()
    return {
        "event": "live_capture_completed",
        "capture_markets": [item.market.stable_key() for item in watchlist],
        "registry_sha256": watchlist[0].registry_sha256,
        "segments": summaries,
        "result_sha256": digest,
        "order_submission_available": False,
        "mapping_approved": False,
        "shadow_ready": False,
    }
