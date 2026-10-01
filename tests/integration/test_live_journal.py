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
from susqali.simulation.recorded import RecordedEvent, load_bot_recording
from susqali.storage.live import JournalError, JournalSink, LiveJournal, decode_event, encode_event
from tests.integration.test_financial_pipeline import MARKET, NOW, normalized_three_venue_snapshot


def event() -> RecordedEvent:
    quote = normalized_three_venue_snapshot((Venue.KALSHI,)).streams[0].quote
    assert quote is not None
    return RecordedEvent(quote.event_id, NOW, "snapshot", MARKET, quote=quote)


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
