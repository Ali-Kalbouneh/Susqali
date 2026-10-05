"""Transactional hash-chained canonical journal with verified backup and replay export."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from susqali.domain.events import MarketDataQuote
from susqali.domain.values import Identifier, MarketKey, Venue, utc
from susqali.simulation.recorded import RecordedEvent, _parse, _unique


class JournalError(RuntimeError):
    pass


def encode_event(event: RecordedEvent) -> bytes:
    value: dict[str, object] = {
        "schema_version": 1,
        "event_id": event.event_id.value,
        "at": event.at.isoformat(),
        "kind": event.kind,
        "market_key": event.market.stable_key(),
    }
    q = event.quote
    if q is not None:
        value["quote"] = {
            "venue": q.venue.value,
            "venue_market_id": q.venue_market_id.value,
            "bid_ticks": q.best_bid.ticks if q.best_bid else None,
            "ask_ticks": q.best_ask.ticks if q.best_ask else None,
            "bid_size": str(q.bid_size),
            "ask_size": str(q.ask_size),
            "event_timestamp": q.event_timestamp.isoformat(),
            "received_timestamp": q.received_timestamp.isoformat(),
            "status": q.status.value,
            "sequence": q.sequence,
        }
    elif event.kind == "disconnect":
        assert event.venue is not None and event.venue_market_id is not None
        value.update(venue=event.venue.value, venue_market_id=event.venue_market_id.value)
    elif event.kind == "settlement":
        value["outcome_yes"] = event.outcome_yes
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def decode_event(payload: bytes) -> RecordedEvent:
    try:
        return _parse(json.loads(payload, object_pairs_hook=_unique))
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        raise JournalError("journal_payload_invalid") from exc


class LiveJournal:
    """Single writer, FULL-synchronous WAL. A bad record prevents future appends."""

    def __init__(self, path: Path, *, maximum_bytes: int = 500_000_000) -> None:
        if (
            str(path) in ("", ":memory:")
            or path.is_symlink()
            or type(maximum_bytes) is not int
            or maximum_bytes < 10000
        ):
            raise JournalError("invalid_journal_policy")
        self.path = path
        self.maximum_bytes = maximum_bytes
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with closing(self.connect()) as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS events (revision INTEGER PRIMARY KEY, "
                    "payload BLOB NOT NULL, prior TEXT NOT NULL, digest TEXT NOT NULL)"
                )
            os.chmod(path, 0o600)
            self.verify()
        except (OSError, sqlite3.Error) as exc:
            raise JournalError("journal_unavailable") from exc

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def verify(self) -> tuple[int, str]:
        prior, count = "0" * 64, 0
        last_at = None
        try:
            with closing(self.connect()) as connection:
                if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise JournalError("journal_integrity_failure")
                for revision, payload, previous, digest in connection.execute(
                    "SELECT revision,payload,prior,digest FROM events ORDER BY revision"
                ):
                    count += 1
                    if (
                        revision != count
                        or previous != prior
                        or hashlib.sha256(prior.encode() + payload).hexdigest() != digest
                    ):
                        raise JournalError("journal_chain_invalid")
                    event = decode_event(payload)
                    if last_at is not None and event.at <= last_at:
                        raise JournalError("journal_time_regressed")
                    last_at = event.at
                    prior = digest
        except (sqlite3.Error, OSError) as exc:
            raise JournalError("journal_unavailable") from exc
        return count, prior

    def append(self, event: RecordedEvent) -> int:
        if not isinstance(event, RecordedEvent):
            raise JournalError("journal_event_invalid")
        return self.append_many((event,))

    def append_many(self, events: tuple[RecordedEvent, ...]) -> int:
        """Commit a bounded ordered batch with the same per-event checksum chain."""
        if (
            not isinstance(events, tuple)
            or not 1 <= len(events) <= 1024
            or not all(isinstance(event, RecordedEvent) for event in events)
        ):
            raise JournalError("journal_event_invalid")
        payloads = tuple(encode_event(event) for event in events)
        payload_size = sum(map(len, payloads))
        if payload_size > 1_000_000:
            raise JournalError("journal_event_oversized")
        try:
            size = sum(
                p.stat().st_size for p in (self.path, Path(str(self.path) + "-wal")) if p.exists()
            )
            if size + payload_size > self.maximum_bytes:
                raise JournalError("journal_capacity_exceeded")
            with closing(self.connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                latest = connection.execute(
                    "SELECT revision,payload,prior,digest FROM events "
                    "ORDER BY revision DESC LIMIT 1"
                ).fetchone()
                revision, prior = 1, "0" * 64
                last_at = None
                if latest is not None:
                    revision, last_payload, previous, prior = latest
                    if hashlib.sha256(previous.encode() + last_payload).hexdigest() != prior:
                        raise JournalError("journal_chain_invalid")
                    last_at = decode_event(last_payload).at
                    revision += 1
                rows = []
                for event, payload in zip(events, payloads, strict=True):
                    if last_at is not None and event.at <= last_at:
                        raise JournalError("journal_time_regressed")
                    digest = hashlib.sha256(prior.encode() + payload).hexdigest()
                    rows.append((revision, payload, prior, digest))
                    last_at, prior = event.at, digest
                    revision += 1
                connection.executemany("INSERT INTO events VALUES (?,?,?,?)", rows)
                connection.execute("COMMIT")
                return int(revision - 1)
        except (sqlite3.Error, OSError) as exc:
            raise JournalError("journal_write_failed") from exc

    def events(self, *, maximum_events: int = 10000) -> tuple[RecordedEvent, ...]:
        count, _ = self.verify()
        if count > maximum_events:
            raise JournalError("journal_replay_limit_exceeded")
        with closing(self.connect()) as connection:
            return tuple(
                decode_event(row[0])
                for row in connection.execute("SELECT payload FROM events ORDER BY revision")
            )

    def backup(self, destination: Path) -> str:
        if destination.exists() or destination.resolve() == self.path.resolve():
            raise JournalError("backup_destination_exists")
        self.verify()
        try:
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
            with closing(self.connect()) as source, closing(sqlite3.connect(destination)) as target:
                source.backup(target)
            os.chmod(destination, 0o600)
            copied = LiveJournal(destination)
            if copied.verify() != self.verify():
                raise JournalError("backup_verification_failed")
            return hashlib.sha256(destination.read_bytes()).hexdigest()
        except (sqlite3.Error, OSError) as exc:
            raise JournalError("backup_failed") from exc

    def export(self, destination: Path) -> str:
        payload = b"".join(encode_event(event) + b"\n" for event in self.events())
        if not payload or len(payload) > 5_000_000:
            raise JournalError("journal_export_limit_exceeded")
        try:
            descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
        except OSError as exc:
            raise JournalError("journal_export_failed") from exc
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class QuoteDelivery:
    quote: MarketDataQuote
    kind: str
    delivered_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class GapDelivery:
    market: MarketKey
    venue: Venue
    identifier: Identifier
    at: datetime


class JournalSink:
    """Persist delivery order; original source/receipt clocks remain on the quote."""

    def __init__(self, journal: LiveJournal, session_id: str) -> None:
        self.journal, self.session_id = journal, session_id
        self.count, _ = journal.verify()
        prior = journal.events() if self.count else ()
        self.last_at = prior[-1].at if prior else None

    def at(self, proposed: datetime) -> datetime:
        proposed = utc(proposed)
        value = (
            max(proposed, self.last_at + timedelta(microseconds=1)) if self.last_at else proposed
        )
        self.last_at = value
        return value

    def quote(
        self, quote: MarketDataQuote, kind: str, *, delivered_at: datetime | None = None
    ) -> None:
        self.quote_many((quote,), kind, delivered_at=delivered_at)

    def quote_many(
        self,
        quotes: tuple[MarketDataQuote, ...],
        kind: str,
        *,
        delivered_at: datetime | None = None,
    ) -> None:
        """Commit quote/evaluation pairs in order, preserving original quote clocks."""
        if not isinstance(quotes, tuple) or len(quotes) > 512:
            raise JournalError("journal_event_invalid")
        self.deliver_many(tuple(QuoteDelivery(q, kind, delivered_at) for q in quotes))

    def deliver_many(self, deliveries: tuple[QuoteDelivery | GapDelivery, ...]) -> None:
        """Commit mixed quote/gap transitions without changing delivery order."""
        if (
            not isinstance(deliveries, tuple)
            or len(deliveries) > 512
            or any(not isinstance(item, (QuoteDelivery, GapDelivery)) for item in deliveries)
        ):
            raise JournalError("journal_event_invalid")
        if not deliveries:
            return
        count, last_at = self.count, self.last_at
        events = []
        for item in deliveries:
            proposed = utc(
                (item.delivered_at or item.quote.received_timestamp)
                if isinstance(item, QuoteDelivery)
                else item.at
            )
            count += 1
            at = max(proposed, last_at + timedelta(microseconds=1)) if last_at else proposed
            if isinstance(item, GapDelivery):
                events.append(
                    RecordedEvent(
                        Identifier(f"gap:{self.session_id}:{count}"),
                        at,
                        "disconnect",
                        item.market,
                        venue=item.venue,
                        venue_market_id=item.identifier,
                    )
                )
                last_at = at
                continue
            quote = item.quote
            delivered = replace(quote, event_id=Identifier(f"capture:{self.session_id}:{count}"))
            events.append(
                RecordedEvent(delivered.event_id, at, item.kind, quote.market, quote=delivered)
            )
            count += 1
            last_at = at + timedelta(microseconds=1)
            events.append(
                RecordedEvent(
                    Identifier(f"evaluate:{self.session_id}:{count}"),
                    last_at,
                    "evaluate",
                    quote.market,
                )
            )
        self.journal.append_many(tuple(events))
        self.count, self.last_at = count, last_at

    def invalidate(
        self, venue: Venue, identifier: Identifier, market: MarketKey, at: datetime
    ) -> None:
        self.deliver_many((GapDelivery(market, venue, identifier, at),))

    def evaluate(self, market: MarketKey, at: datetime) -> None:
        self.count += 1
        self.journal.append(
            RecordedEvent(
                Identifier(f"evaluate:{self.session_id}:{self.count}"),
                self.at(at),
                "evaluate",
                market,
            )
        )

    def evaluate_many(self, markets: tuple[MarketKey, ...], at: datetime) -> None:
        """One durable transaction for a periodic whole-market evaluation tick."""
        if not markets:
            return
        count, last_at = self.count, self.last_at
        events = []
        for market in markets:
            count += 1
            proposed = utc(at)
            value = max(proposed, last_at + timedelta(microseconds=1)) if last_at else proposed
            events.append(
                RecordedEvent(
                    Identifier(f"evaluate:{self.session_id}:{count}"), value, "evaluate", market
                )
            )
            last_at = value
        self.journal.append_many(tuple(events))
        self.count, self.last_at = count, last_at
