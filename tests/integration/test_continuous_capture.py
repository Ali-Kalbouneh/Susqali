import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from susqali.adapters.streaming import QuoteWindow, StreamError, StreamResult, validate_duration
from susqali.app.capture_rotation import CaptureRotation
from susqali.app.cli import main
from susqali.domain.events import SourceStatus
from susqali.domain.values import Venue
from susqali.operations.competition_markets import load_competition_markets
from susqali.operations.research_config import load_research_config
from susqali.storage.live import LiveJournal
from tests.integration.test_capture_app import fake_feeds
from tests.integration.test_live_journal import event
from tests.integration.test_websocket_streams import (
    FakeConnector,
    FakeSocket,
    VirtualClock,
    susq_join_reply,
)
from tests.unit.test_susq_realtime import session_payload
from tests.unit.test_susq_stream import TID, state


def test_quote_window_bounds_memory_without_losing_observation_counts() -> None:
    quote = event().quote
    assert quote is not None
    window = QuoteWindow(continuous=True)
    for _ in range(20000):
        window.append(quote)
    window.append(replace(quote, status=SourceStatus.DEGRADED))
    assert len(window.samples) == 256
    assert window.counts() == (20001, 20000, 1)
    summary = StreamResult(
        "synthetic", 1, 1, 1, 20000, 0, 0, tuple(window.samples), None, window.counts()
    ).summary()
    assert summary["normalized_observations"] == 20001
    assert summary["degraded_observations"] == 1
    validate_duration(86400, continuous=True)
    for seconds, continuous in [(301, False), (86401, True), (True, True), (1, 1)]:
        with pytest.raises(StreamError):
            validate_duration(seconds, continuous=continuous)  # type: ignore[arg-type]


def test_rotation_preserves_source_threads_original_clocks_and_replay(
    tmp_path: Path, repo_root: Path
) -> None:
    rotation = CaptureRotation(tmp_path, load_research_config(Path("config/research.toml")))
    quote = event().quote
    assert quote is not None
    raw = (repo_root / "tests/fixtures/kalshi/orderbook_snapshot.json").read_text()
    rotation.quote(quote, "snapshot", quote.market)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda _: rotation.source("kalshi_snapshot", raw, event().at, 1, quote.market),
                range(20),
            )
        )
    boundary = event().at + timedelta(seconds=60)
    old = rotation.rotate(boundary)
    assert rotation.current.previous == old.token
    current_events = rotation.current.sink.journal.events()
    assert current_events[0].at == boundary
    carried = current_events[0].quote
    assert carried is not None
    assert carried.event_timestamp == quote.event_timestamp
    assert carried.received_timestamp == quote.received_timestamp
    assert not carried.is_fresh(current_events[1].at, 5000)
    rotation.evaluate(boundary)
    rotation.invalidate(quote.market, Venue.SUSQ, boundary)
    rotation.invalidate(quote.market, quote.venue, boundary)
    assert not rotation.latest
    rotation.source("kalshi_snapshot", raw, boundary, 1, quote.market)
    first = rotation.finish(old, boundary)
    second = rotation.finish(rotation.current, boundary)
    assert first["source_records"] == 20 and second["source_records"] == 1
    assert first["replay_identical"] and second["replay_identical"]
    assert json.loads((tmp_path / f"summary-{old.token}.json").read_text()) == first
    assert (tmp_path / f"summary-{old.token}.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(StreamError, match="market_conflict"):
        rotation.quote(quote, "snapshot", replace(quote.market, jurisdiction="AK"))


def test_rotation_disk_failure_keeps_previous_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rotation = CaptureRotation(tmp_path, load_research_config(Path("config/research.toml")))
    old = rotation.current
    monkeypatch.setattr(
        "susqali.app.capture_rotation.shutil.disk_usage", lambda _: SimpleNamespace(free=999999999)
    )
    with pytest.raises(StreamError, match="disk_reserve"):
        rotation.rotate(event().at)
    assert rotation.current is old


def test_rotation_seed_failure_keeps_previous_writer_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rotation = CaptureRotation(tmp_path, load_research_config(Path("config/research.toml")))
    quote = event().quote
    assert quote is not None
    rotation.quote(quote, "snapshot", quote.market)
    old = rotation.current

    def failed(*args: Any, **kwargs: Any) -> None:
        raise OSError("seed commit failed")

    monkeypatch.setattr(type(old.sink), "quote_many", failed)
    with pytest.raises(OSError, match="seed commit failed"):
        rotation.rotate(event().at + timedelta(seconds=60))
    assert rotation.current is old
    assert old.sink.journal.verify()[0] == 2


@pytest.mark.parametrize("venues", [(Venue.SUSQ,), tuple(Venue)])
def test_full_scope_rotation_uses_bounded_commits_and_keeps_source_clocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, venues: tuple[Venue, ...]
) -> None:
    rotation = CaptureRotation(tmp_path, load_research_config(Path("config/research.toml")))
    quote = event().quote
    assert quote is not None
    for item in load_competition_markets():
        if item.market is not None:
            for venue in venues:
                current = replace(quote, market=item.market, venue=venue)
                rotation.latest[(item.market, venue)] = current
    statements: list[str] = []
    original_connect = LiveJournal.connect

    def connect(self: LiveJournal) -> sqlite3.Connection:
        connection = original_connect(self)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(LiveJournal, "connect", connect)
    old = rotation.current
    boundary = event().at + timedelta(seconds=60)
    assert rotation.rotate(boundary) is old
    assert statements.count("COMMIT") == (1 if len(venues) == 1 else 2)
    recorded = rotation.current.sink.journal.events()
    assert len(recorded) == 2 * 233 * len(venues)
    carried = tuple(row.quote for row in recorded if row.quote is not None)
    assert {(q.market, q.venue) for q in carried} == set(rotation.latest)
    assert all(
        q.event_timestamp == quote.event_timestamp
        and q.received_timestamp == quote.received_timestamp
        and not q.is_fresh(boundary, 5000)
        for q in carried
    )


def test_connected_capture_rotates_without_resubscribing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_feeds(monkeypatch)
    monkeypatch.setattr("susqali.app.capture.SEGMENT_SECONDS", 0.03)
    starts: list[str] = []

    def feed_for(name: str) -> Any:
        async def feed(*_: Any, **kwargs: Any) -> StreamResult:
            starts.append(name)
            assert kwargs["continuous"] is True
            quote = event().quote
            assert quote is not None
            kwargs["on_quote"](quote, "snapshot")
            await asyncio.sleep(0.08)
            kwargs["on_quote"](quote, "update")
            await asyncio.sleep(0.04)
            kwargs["on_invalidate"]()
            return StreamResult(name, 1, 1, 1, 1, 0, 0, (quote, quote), None)

        return feed

    for name in ("run_kalshi_stream", "run_susq_stream", "probe_polymarket_stream"):
        monkeypatch.setattr(f"susqali.app.capture.{name}", feed_for(name))
    assert (
        main(["capture-live", "--continuous", "--duration", "1", "--directory", str(tmp_path)]) == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert len(starts) == 3 and len(result["segments"]) >= 2
    assert len(result["streams"]) == 3
    assert all(s["connections"] == 1 for s in result["streams"])
    assert all(s["replay_identical"] for s in result["segments"])
    assert result["order_submission_available"] is False
    for index, segment in enumerate(result["segments"]):
        assert segment["previous_segment"] == (
            result["segments"][index - 1]["segment"] if index else None
        )
        events = LiveJournal(tmp_path / f"capture-{segment['segment']}.sqlite3").events()
        if index < len(result["segments"]) - 1:
            assert not any(e.kind == "disconnect" for e in events)


def test_continuous_source_failure_cancels_other_feeds_and_does_not_publish_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_feeds(monkeypatch)
    cancelled: list[bool] = []

    async def fail(*_: Any, **kwargs: Any) -> StreamResult:
        await asyncio.sleep(0)
        kwargs["on_source"]("account", '{"token":"private-fixture"}', event().at, 1)
        raise AssertionError("unreachable")

    async def wait(*_: Any, **__: Any) -> StreamResult:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
        raise AssertionError("unreachable")

    monkeypatch.setattr("susqali.app.capture.run_kalshi_stream", fail)
    monkeypatch.setattr("susqali.app.capture.run_susq_stream", wait)
    monkeypatch.setattr("susqali.app.capture.probe_polymarket_stream", wait)
    assert (
        main(["capture-live", "--continuous", "--duration", "1", "--directory", str(tmp_path)]) == 2
    )
    assert "private-fixture" not in capsys.readouterr().out
    assert cancelled == [True, True]
    assert not (tmp_path / "health.json").exists()


def test_rotation_rejects_a_backup_with_different_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rotation = CaptureRotation(tmp_path, load_research_config(Path("config/research.toml")))
    quote = event().quote
    assert quote is not None
    rotation.quote(quote, "snapshot", quote.market)
    original = LiveJournal.backup

    def changed(self: LiveJournal, destination: Path) -> str:
        digest = original(self, destination)
        journal = LiveJournal(destination)
        journal.append(replace(event(), at=event().at + timedelta(seconds=10)))
        return digest

    monkeypatch.setattr(LiveJournal, "backup", changed)
    with pytest.raises(StreamError, match="replay_conflict"):
        rotation.finish(rotation.current, event().at)
    assert not (tmp_path / "health.json").exists()


def test_susq_renews_before_expiry_with_fresh_join_and_invalidation(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from susqali.adapters.susq.realtime import RealtimeSession
    from susqali.adapters.susq.stream import run_susq_stream
    from susqali.operations.secrets import ApiCredential

    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.susq.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    minted: list[float] = []
    now = event().at

    def session(_: ApiCredential) -> RealtimeSession:
        minted.append(timer.value)
        raw = session_payload()
        raw["expiresAt"] = (now + timedelta(seconds=timer.value + 75)).isoformat()
        return RealtimeSession.parse(json.dumps(raw).encode())

    heartbeat = json.dumps(
        {"topic": "phoenix", "event": "phx_reply", "ref": "2", "payload": {"status": "ok"}}
    )
    sockets = [FakeSocket([susq_join_reply(), heartbeat], timer) for _ in range(3)]
    invalidated: list[float] = []
    result = asyncio.run(
        run_susq_stream(
            ApiCredential("synthetic"),
            slug="midterm-elections",
            market_id="318",
            expected_title=state(repo_root).detail.title,
            market=event().market,
            duration_seconds=40,
            continuous=True,
            connector=FakeConnector(sockets),
            sleeper=timer.sleep,
            clock=lambda: now + timedelta(seconds=timer.value),
            session_loader=session,
            identity_loader=lambda *_: TID,
            detail_loader=lambda: state(repo_root).detail,
            on_invalidate=lambda: invalidated.append(timer.value),
        )
    )
    assert result.connections == result.subscriptions == len(minted) == 3
    assert result.failures == 0
    assert len(invalidated) == 3  # two planned renewals and final closure
    assert all(json.loads(s.sent[0])["event"] == "phx_join" for s in sockets)
    assert result.snapshots >= 3 and result.observation_counts is not None
    assert result.summary()["normalized_observations"] == result.observation_counts[0]


def test_early_feed_fault_cancels_remaining_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_feeds(monkeypatch)
    monkeypatch.setattr("susqali.app.capture.SEGMENT_SECONDS", 0.01)
    cancelled: list[bool] = []

    async def failed(*_: Any, **__: Any) -> StreamResult:
        return StreamResult("synthetic", 1, 0, 0, 0, 0, 1, (), "metadata_changed")

    async def wait(*_: Any, **__: Any) -> StreamResult:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
        raise AssertionError("unreachable")

    monkeypatch.setattr("susqali.app.capture.run_kalshi_stream", failed)
    monkeypatch.setattr("susqali.app.capture.run_susq_stream", wait)
    monkeypatch.setattr("susqali.app.capture.probe_polymarket_stream", wait)
    assert (
        main(["capture-live", "--continuous", "--duration", "1", "--directory", str(tmp_path)]) == 2
    )
    assert "metadata_changed" not in capsys.readouterr().out
    assert cancelled == [True, True]
