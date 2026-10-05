import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from susqali.domain.values import Identifier, Venue
from susqali.operations.competition_markets import load_competition_markets
from susqali.simulation.recorded import RecordedEvent, load_bot_recording
from susqali.storage.live import (
    GapDelivery,
    JournalError,
    JournalSink,
    LiveJournal,
    QuoteDelivery,
    decode_event,
    encode_event,
)
from tests.integration.test_financial_pipeline import MARKET, NOW, normalized_three_venue_snapshot


def event() -> RecordedEvent:
    quote = normalized_three_venue_snapshot((Venue.KALSHI,)).streams[0].quote
    assert quote is not None
    return RecordedEvent(quote.event_id, NOW, "snapshot", MARKET, quote=quote)


def test_batched_events_preserve_exact_individual_checksum_chain(tmp_path: Path) -> None:
    events = tuple(replace(event(), at=NOW + timedelta(seconds=i)) for i in range(4))
    individual, batch = (
        LiveJournal(tmp_path / "individual.sqlite3"),
        LiveJournal(tmp_path / "batch.sqlite3"),
    )
    for row in events:
        individual.append(row)
    assert batch.append_many(events) == 4
    assert batch.events() == events and batch.verify() == individual.verify()


def test_batch_insert_failure_rolls_back_every_new_event(tmp_path: Path) -> None:
    journal = LiveJournal(tmp_path / "batch.sqlite3")
    journal.append(event())
    with closing(journal.connect()) as connection:
        connection.execute(
            "CREATE TRIGGER reject_third BEFORE INSERT ON events WHEN NEW.revision=3 "
            "BEGIN SELECT RAISE(ABORT, 'test_failure'); END"
        )
    with pytest.raises(JournalError, match="write_failed"):
        journal.append_many(tuple(replace(event(), at=NOW + timedelta(seconds=i)) for i in (1, 2)))
    assert journal.events() == (event(),) and journal.verify()[0] == 1


def test_batch_time_regression_never_commits_a_partial_prefix(tmp_path: Path) -> None:
    journal = LiveJournal(tmp_path / "batch.sqlite3")
    journal.append(event())
    with pytest.raises(JournalError, match="time_regressed"):
        journal.append_many((replace(event(), at=NOW + timedelta(seconds=1)), event()))
    assert journal.events() == (event(),)
    with pytest.raises(JournalError, match="event_invalid"):
        journal.append_many(())


def test_whole_market_evaluation_uses_one_commit_and_preserves_event_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = LiveJournal(tmp_path / "tick.sqlite3")
    sink = JournalSink(journal, "batch")
    statements: list[str] = []
    original = journal.connect

    def connect() -> sqlite3.Connection:
        connection = original()
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(journal, "connect", connect)
    markets = tuple(item.market for item in load_competition_markets() if item.market is not None)
    sink.evaluate_many(markets, NOW)
    assert statements.count("COMMIT") == 1
    events = journal.events()
    assert len(events) == len(markets) == 233
    assert tuple(row.market for row in events) == markets
    assert all(first.at < second.at for first, second in pairwise(events))
    assert sink.count == 233


def test_failed_batch_keeps_sink_cursor_and_existing_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = LiveJournal(tmp_path / "tick.sqlite3")
    sink = JournalSink(journal, "batch")
    sink.evaluate(MARKET, NOW)
    original = (sink.count, sink.last_at)

    def failed(events: tuple[RecordedEvent, ...]) -> int:
        raise JournalError("journal_write_failed")

    monkeypatch.setattr(journal, "append_many", failed)
    with pytest.raises(JournalError):
        sink.evaluate_many((MARKET,), NOW + timedelta(seconds=1))
    assert (sink.count, sink.last_at) == original and journal.verify()[0] == 1


def test_batched_quotes_preserve_individual_events_and_checksum_chain(tmp_path: Path) -> None:
    quote = event().quote
    assert quote is not None
    quotes = tuple(
        replace(quote, market=item.market)
        for item in load_competition_markets()
        if item.market is not None
    )
    individual = JournalSink(LiveJournal(tmp_path / "individual.sqlite3"), "same")
    batch = JournalSink(LiveJournal(tmp_path / "batch.sqlite3"), "same")
    boundary = NOW + timedelta(seconds=60)
    for current in quotes:
        individual.quote(current, "snapshot", delivered_at=boundary)
    batch.quote_many(quotes, "snapshot", delivered_at=boundary)
    assert batch.journal.events() == individual.journal.events()
    assert batch.journal.verify() == individual.journal.verify()
    assert (batch.count, batch.last_at) == (individual.count, individual.last_at)
    assert all(
        row.quote is None or row.quote.received_timestamp == quote.received_timestamp
        for row in batch.journal.events()
    )


def test_failed_quote_batch_rolls_back_events_and_sink_cursor(tmp_path: Path) -> None:
    quote = event().quote
    assert quote is not None
    sink = JournalSink(LiveJournal(tmp_path / "batch.sqlite3"), "same")
    sink.quote(quote, "snapshot")
    cursor = sink.count, sink.last_at
    before = sink.journal.events()
    with closing(sink.journal.connect()) as connection:
        connection.execute(
            "CREATE TRIGGER reject_sixth BEFORE INSERT ON events WHEN NEW.revision=6 "
            "BEGIN SELECT RAISE(ABORT, 'test_failure'); END"
        )
    with pytest.raises(JournalError, match="write_failed"):
        sink.quote_many((quote, quote), "snapshot")
    assert sink.journal.events() == before and (sink.count, sink.last_at) == cursor


def test_quote_batch_bound_and_empty_batch_preserve_cursor(tmp_path: Path) -> None:
    quote = event().quote
    assert quote is not None
    sink = JournalSink(LiveJournal(tmp_path / "batch.sqlite3"), "same")
    sink.quote_many((), "snapshot")
    assert sink.count == 0 and sink.last_at is None
    with pytest.raises(JournalError, match="event_invalid"):
        sink.quote_many((quote,) * 513, "snapshot")
    assert sink.journal.verify()[0] == 0


def test_mixed_delivery_commit_preserves_gap_order_and_original_clocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    quote = event().quote
    assert quote is not None
    individual = JournalSink(LiveJournal(tmp_path / "individual.sqlite3"), "same")
    batch = JournalSink(LiveJournal(tmp_path / "batch.sqlite3"), "same")
    individual.quote(quote, "snapshot")
    individual.invalidate(quote.venue, quote.venue_market_id, quote.market, NOW)
    individual.quote(quote, "update")
    statements: list[str] = []
    original = batch.journal.connect

    def connect() -> sqlite3.Connection:
        connection = original()
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(batch.journal, "connect", connect)
    batch.deliver_many(
        (
            QuoteDelivery(quote, "snapshot"),
            GapDelivery(quote.market, quote.venue, quote.venue_market_id, NOW),
            QuoteDelivery(quote, "update"),
        )
    )
    assert statements.count("COMMIT") == 1
    assert batch.journal.events() == individual.journal.events()
    assert batch.journal.verify() == individual.journal.verify()
    assert [row.kind for row in batch.journal.events()] == [
        "snapshot",
        "evaluate",
        "disconnect",
        "update",
        "evaluate",
    ]
    assert all(
        row.quote is None or row.quote.received_timestamp == quote.received_timestamp
        for row in batch.journal.events()
    )


def test_mixed_delivery_failure_keeps_gap_and_quote_cursor_unpublished(tmp_path: Path) -> None:
    quote = event().quote
    assert quote is not None
    sink = JournalSink(LiveJournal(tmp_path / "batch.sqlite3"), "same")
    with closing(sink.journal.connect()) as connection:
        connection.execute(
            "CREATE TRIGGER reject_gap BEFORE INSERT ON events WHEN NEW.revision=3 "
            "BEGIN SELECT RAISE(ABORT, 'test_failure'); END"
        )
    with pytest.raises(JournalError, match="write_failed"):
        sink.deliver_many(
            (
                QuoteDelivery(quote, "snapshot"),
                GapDelivery(quote.market, quote.venue, quote.venue_market_id, NOW),
                QuoteDelivery(quote, "update"),
            )
        )
    assert sink.journal.verify()[0] == sink.count == 0 and sink.last_at is None
    invalid_cases: tuple[object, ...] = (
        [],
        ("invalid",),
        (QuoteDelivery(quote, "snapshot"),) * 513,
    )
    for invalid in invalid_cases:
        with pytest.raises(JournalError, match="event_invalid"):
            sink.deliver_many(invalid)  # type: ignore[arg-type]


def test_roundtrip_restart_backup_and_export(tmp_path: Path) -> None:
    path = tmp_path / "live.sqlite3"
    store = LiveJournal(path)
    original = event()
    assert decode_event(encode_event(original)) == original
    assert store.append(original) == 1
    assert LiveJournal(path).events() == (original,)
    assert path.stat().st_mode & 0o777 == 0o600
    source = tmp_path / "events.jsonl"
    digest = store.export(source)
    restored, saved_digest = load_bot_recording(source)
    assert restored == (original,) and digest == saved_digest
    assert len(store.backup(tmp_path / "backup.sqlite3")) == 64
    assert LiveJournal(tmp_path / "backup.sqlite3").events() == restored
    output = subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; from susqali.storage.live import LiveJournal; "
            "import sys; print(LiveJournal(Path(sys.argv[1])).verify())",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert store.verify()[1] in output.stdout
    with pytest.raises(JournalError):
        store.backup(path)
    with pytest.raises(JournalError):
        store.backup(tmp_path / "backup.sqlite3")
    with pytest.raises(JournalError):
        store.export(source)
    with pytest.raises(JournalError):
        store.append(original)
    with pytest.raises(JournalError):
        store.append("invalid")  # type: ignore[arg-type]


def test_corruption_and_capacity_fail_closed(tmp_path: Path) -> None:
    store = LiveJournal(tmp_path / "small.sqlite3", maximum_bytes=10000)
    with pytest.raises(JournalError, match="capacity"):
        for i in range(100):
            store.append(replace(event(), at=NOW + timedelta(seconds=i)))
    store = LiveJournal(tmp_path / "bad.sqlite3")
    store.append(event())
    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute("UPDATE events SET digest='invalid'")
        connection.commit()
    with pytest.raises(JournalError):
        store.verify()
    with pytest.raises(JournalError):
        LiveJournal(store.path)
    with pytest.raises(JournalError):
        store.append(replace(event(), at=NOW + timedelta(seconds=1)))
    with pytest.raises(JournalError):
        store.backup(tmp_path / "not-a-valid-backup.sqlite3")
    with pytest.raises(JournalError):
        decode_event(b'{"untrusted":"data"}')
    with pytest.raises(JournalError):
        LiveJournal(Path(":memory:"))
    with pytest.raises(JournalError):
        LiveJournal(tmp_path / "zero.sqlite3", maximum_bytes=0)
    with pytest.raises(JournalError):
        LiveJournal(tmp_path)


def test_delivery_clock_order_unique_ids_and_disconnects(tmp_path: Path) -> None:
    journal = LiveJournal(tmp_path / "sink.sqlite3")
    sink = JournalSink(journal, "synthetic-session")
    quote = event().quote
    assert quote is not None
    sink.quote(quote, "snapshot")
    sink.quote(quote, "snapshot")
    sink.invalidate(quote.venue, quote.venue_market_id, MARKET, NOW)
    events = journal.events()
    assert all(a.at < b.at for a, b in pairwise(events))
    assert len({e.event_id for e in events}) == 5
    assert events[0].quote is not None and events[0].quote.event_timestamp == quote.event_timestamp
    restarted = JournalSink(LiveJournal(journal.path), "next-session")
    restarted.quote(quote, "snapshot")
    assert journal.events()[-1].at > events[-1].at
    with pytest.raises(JournalError):
        journal.events(maximum_events=2)
    empty = LiveJournal(tmp_path / "empty.sqlite3")
    with pytest.raises(JournalError):
        empty.export(tmp_path / "empty.jsonl")


def test_all_event_types_retain_exact_values() -> None:
    for e in (
        RecordedEvent(Identifier("eval"), NOW, "evaluate", MARKET),
        RecordedEvent(Identifier("settle"), NOW, "settlement", MARKET, outcome_yes=False),
        RecordedEvent(
            Identifier("gap"),
            NOW,
            "disconnect",
            MARKET,
            venue=Venue.KALSHI,
            venue_market_id=Identifier("ticker"),
        ),
    ):
        assert decode_event(encode_event(e)) == e
