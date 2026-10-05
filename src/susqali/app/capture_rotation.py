"""Rotate durable journals independently of live feed connection lifetimes."""

from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from susqali.adapters.streaming import StreamError
from susqali.app.captured_shadow import replay_captured
from susqali.domain.events import MarketDataQuote
from susqali.domain.values import Identifier, MarketKey, Venue
from susqali.operations.health import write_health
from susqali.operations.research_config import ResearchConfig
from susqali.storage.capture_context import CaptureProvenance
from susqali.storage.live import GapDelivery, JournalSink, LiveJournal, QuoteDelivery
from susqali.storage.source import SourceJournal


@dataclass(frozen=True, slots=True)
class Segment:
    token: str
    previous: str | None
    sink: JournalSink
    source: SourceJournal


@dataclass(frozen=True, slots=True)
class InvalidationDelivery:
    market: MarketKey
    venue: Venue
    at: datetime


class CaptureRotation:
    """One locked writer target; REST source callbacks also run on worker threads."""

    def __init__(
        self,
        directory: Path,
        research: ResearchConfig,
        *,
        provenance: CaptureProvenance | None = None,
    ) -> None:
        self.directory, self.research = directory, research
        self.provenance = provenance
        self.lock = threading.RLock()
        self.latest: dict[tuple[MarketKey, Venue], MarketDataQuote] = {}
        self.identities: dict[tuple[MarketKey, Venue], Identifier] = {}
        self.markets: set[MarketKey] = set()
        self.current = self.new_segment(None)

    def new_segment(self, previous: str | None) -> Segment:
        if shutil.disk_usage(self.directory).free < 1_000_000_000:
            raise StreamError("capture_disk_reserve_exhausted")
        token = uuid4().hex
        return Segment(
            token,
            previous,
            JournalSink(LiveJournal(self.directory / f"capture-{token}.sqlite3"), token),
            SourceJournal(self.directory / f"source-{token}.sqlite3"),
        )

    def quote(self, quote: MarketDataQuote, kind: str, expected: MarketKey) -> None:
        if quote.market != expected:
            raise StreamError("capture_market_conflict")
        with self.lock:
            self.current.sink.quote(quote, kind)
            self.identities[(quote.market, quote.venue)] = quote.venue_market_id
            self.latest[(quote.market, quote.venue)] = quote
            self.markets.add(quote.market)

    def source(
        self, kind: str, raw: str | bytes, at: datetime, connection: int, market: MarketKey
    ) -> None:
        with self.lock:
            self.current.source.append(kind, raw, at, market, connection)

    def source_scoped(
        self, kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int
    ) -> None:
        with self.lock:
            self.current.source.append_scoped(kind, raw, at, identifier, connection)

    def invalidate(self, market: MarketKey, venue: Venue, at: datetime) -> None:
        with self.lock:
            key = market, venue
            if key not in self.latest:
                return
            if key in self.identities:
                self.current.sink.invalidate(venue, self.identities[key], market, at)
            self.latest.pop(key)

    def deliver_many(self, deliveries: tuple[QuoteDelivery | InvalidationDelivery, ...]) -> None:
        """Publish latest state only after the entire ordered batch commits."""
        if not isinstance(deliveries, tuple) or len(deliveries) > 128:
            raise StreamError("capture_delivery_batch_invalid")
        with self.lock:
            latest, identities, markets = (
                dict(self.latest),
                dict(self.identities),
                set(self.markets),
            )
            records: list[QuoteDelivery | GapDelivery] = []
            for item in deliveries:
                if isinstance(item, QuoteDelivery):
                    key = item.quote.market, item.quote.venue
                    records.append(item)
                    latest[key] = item.quote
                    identities[key] = item.quote.venue_market_id
                    markets.add(item.quote.market)
                elif isinstance(item, InvalidationDelivery):
                    key = item.market, item.venue
                    if key in latest:
                        records.append(
                            GapDelivery(item.market, item.venue, identities[key], item.at)
                        )
                        latest.pop(key)
                else:
                    raise StreamError("capture_delivery_batch_invalid")
            self.current.sink.deliver_many(tuple(records))
            self.latest, self.identities, self.markets = latest, identities, markets

    def evaluate(self, at: datetime) -> None:
        with self.lock:
            self.current.sink.evaluate_many(
                tuple(sorted(self.markets, key=lambda m: m.stable_key())), at
            )

    def rotate(self, at: datetime) -> Segment:
        with self.lock:
            old = self.current
            target = self.new_segment(old.token)
            # Seed immutable state, keeping original source/receipt timestamps.
            # Evaluation uses the rotation clock; an old quote stays stale.
            quotes = tuple(
                self.latest[key]
                for key in sorted(self.latest, key=lambda k: (k[0].stable_key(), k[1].value))
            )
            for offset in range(0, len(quotes), 512):
                target.sink.quote_many(quotes[offset : offset + 512], "snapshot", delivered_at=at)
            # A failed seed must not redirect subsequent source records to a
            # partially initialized journal. Publication happens after all commits.
            self.current = target
            return old

    def finish(self, segment: Segment, at: datetime) -> dict[str, object]:
        journal = segment.sink.journal
        source_count, source_chain = segment.source.verify()
        count, chain = journal.verify()
        export_hash = journal.export(self.directory / f"capture-{segment.token}.jsonl")
        backup_path = self.directory / f"backup-{segment.token}.sqlite3"
        backup_hash = journal.backup(backup_path)
        replay = replay_captured(journal.events(), self.research)
        if (
            replay.digest()
            != replay_captured(LiveJournal(backup_path).events(), self.research).digest()
        ):
            raise StreamError("capture_replay_conflict")
        summary: dict[str, object] = {
            "segment": segment.token,
            "previous_segment": segment.previous,
            "events": count,
            "source_records": source_count,
            "source_chain_sha256": source_chain,
            "source_batch_coverage_complete": False,
            "chain_sha256": chain,
            "export_sha256": export_hash,
            "backup_sha256": backup_hash,
            "blocked_shadow_sha256": replay.digest(),
            "research_config_hash": self.research.config_hash,
            "research_policy": self.research.public_summary(),
            "replay_configuration_sha256": replay.config_hash,
            "shadow_decisions": len(replay.decisions),
            "replay_identical": True,
            "hypothetical_account": True,
            "connections_kept_open_during_rotation": True,
        }
        if self.provenance is not None:
            summary.update(self.provenance.public_summary())
        temporary = self.directory / f".summary-{segment.token}.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as output:
            json.dump(summary, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.directory / f"summary-{segment.token}.json")
        write_health(self.directory, at=at, events=count, segment=segment.token)
        return summary
