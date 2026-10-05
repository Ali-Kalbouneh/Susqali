import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from susqali.adapters.streaming import StreamError, StreamResult
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.app.capture_rotation import CaptureRotation, InvalidationDelivery, Segment
from susqali.app.competition_connected import capture_competition_connected
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Venue
from susqali.operations.capture_markets import load_capture_markets
from susqali.operations.competition_markets import CompetitionMarket, load_competition_markets
from susqali.operations.research_config import load_research_config
from susqali.operations.secrets import ApiCredential
from susqali.simulation.recorded import RecordedEvent
from susqali.storage.archive import archive_journal, restore_archive
from susqali.storage.capture_context import capture_context, decode_context
from susqali.storage.live import JournalError, LiveJournal, QuoteDelivery
from susqali.storage.source import SourceJournal
from tests.integration.test_live_journal import event
from tests.unit.test_susq_multiplex import mux
from tests.unit.test_susq_stream import TID, state


def test_rotation_mixed_delivery_state_changes_only_after_full_commit(tmp_path: Path) -> None:
    quote = event().quote
    assert quote is not None
    rotation = CaptureRotation(tmp_path, load_research_config(Path("config/research.toml")))
    deliveries = (
        QuoteDelivery(quote, "snapshot"),
        InvalidationDelivery(quote.market, quote.venue, quote.received_timestamp),
        QuoteDelivery(quote, "update"),
    )
    with closing(rotation.current.sink.journal.connect()) as connection:
        connection.execute(
            "CREATE TRIGGER reject_gap BEFORE INSERT ON events WHEN NEW.revision=3 "
            "BEGIN SELECT RAISE(ABORT, 'test_failure'); END"
        )
    with pytest.raises(JournalError):
        rotation.deliver_many(deliveries)
    assert not rotation.latest and not rotation.identities and not rotation.markets
    assert rotation.current.sink.count == 0 and rotation.current.sink.last_at is None
    with closing(rotation.current.sink.journal.connect()) as connection:
        connection.execute("DROP TRIGGER reject_gap")
    rotation.deliver_many(deliveries)
    assert rotation.latest == {(quote.market, quote.venue): quote}
    assert [row.kind for row in rotation.current.sink.journal.events()] == [
        "snapshot",
        "evaluate",
        "disconnect",
        "update",
        "evaluate",
    ]
    before = rotation.current.sink.journal.verify()
    invalid_cases: tuple[object, ...] = ([], ("invalid",), deliveries * 43)
    for invalid in invalid_cases:
        with pytest.raises(StreamError, match="batch_invalid"):
            rotation.deliver_many(invalid)  # type: ignore[arg-type]
    assert rotation.current.sink.journal.verify() == before


def options(repo_root: Path, tmp_path: Path) -> dict[str, Any]:
    reference = load_capture_markets(("318",))[0]
    subject = mux(repo_root)
    rows = tuple(subject.markets.values())
    watched = (
        CompetitionMarket(
            reference.market, "318", rows[0].title, reference.registry_sha256, "research"
        ),
        CompetitionMarket(None, "319", rows[1].title, reference.registry_sha256, "research"),
    )
    return dict(
        directory=tmp_path,
        duration_seconds=1,
        watchlist=watched,
        references=(reference,),
        catalog=TournamentCatalog("midterm-elections", rows, 1),
        tournament_id=TID,
        research=load_research_config(Path("config/research.toml")),
        kalshi=object(),
        susq=ApiCredential("synthetic"),
        code_revision="a" * 40,
    )


def feeds(repo_root: Path, monkeypatch: pytest.MonkeyPatch, *, pause: float = 0) -> None:
    async def competition(*args: Any, **kwargs: Any) -> dict[str, object]:
        for identifier in ("318", "319"):
            await asyncio.to_thread(
                kwargs["on_source"],
                "susq_connection",
                '{"state":"connected"}',
                event().at,
                identifier,
                1,
            )
        kwargs["on_book"](state(repo_root), event().at)
        # This market has no canonical date; preserve its source without inventing one.
        kwargs["on_book"](
            replace(
                state(repo_root),
                detail=replace(
                    state(repo_root).detail,
                    market_id=type(state(repo_root).detail.market_id)("319"),
                ),
            ),
            event().at,
        )
        await asyncio.sleep(pause)
        for identifier in ("318", "319"):
            kwargs["on_invalidate"](identifier)
            await asyncio.to_thread(
                kwargs["on_source"],
                "susq_connection",
                '{"state":"disconnected"}',
                event().at,
                identifier,
                1,
            )
        return {"initialization_complete": True, "order_submission_available": False}

    async def reference(*args: Any, **kwargs: Any) -> StreamResult:
        quote = event().quote
        assert quote is not None
        venue = Venue.KALSHI if "ticker" in kwargs else Venue.POLYMARKET
        quote = replace(quote, market=kwargs["market"], venue=venue)
        kwargs["on_quote"](quote, "snapshot")
        if venue is Venue.KALSHI:
            kwargs["on_quote"](
                replace(
                    quote, sequence=(quote.sequence or 0) + 1, event_id=type(quote.event_id)("next")
                ),
                "update",
            )
        await asyncio.sleep(pause)
        kwargs["on_invalidate"]()
        return StreamResult(venue.value, 1, 1, 1, 0, 0, 0, (quote,), None)

    monkeypatch.setattr("susqali.app.competition_connected.run_competition_stream", competition)

    async def shared(*args: Any, **kwargs: Any) -> StreamResult:
        ticker, market = kwargs["markets"][0]
        return await reference(
            ticker=ticker,
            market=market,
            on_quote=kwargs["on_quote"],
            on_invalidate=lambda: kwargs["on_invalidate"](market),
        )

    monkeypatch.setattr("susqali.app.competition_connected.run_kalshi_multi_stream", shared)
    monkeypatch.setattr("susqali.app.competition_connected.probe_polymarket_stream", reference)


def test_whole_capture_publishes_only_durable_state_and_archives_scoped_sources(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch)
    observed: list[CanonicalMarketState] = []

    def inspect(current: CanonicalMarketState) -> None:
        if current.streams:
            assert (
                sum(LiveJournal(path).verify()[0] for path in tmp_path.glob("capture-*.sqlite3"))
                > 0
            )
        observed.append(current)

    report = asyncio.run(
        capture_competition_connected(**options(repo_root, tmp_path), on_state=inspect)
    )
    assert report["competition_markets"] == 2 and report["reference_markets"] == 1
    assert report["canonical_identity_unavailable"] == ["319"]
    assert report["source_records"] == 4 and int(str(report["events"])) > 0
    assert not report["order_submission_available"] and not report["shadow_ready"]
    assert any(len(current.streams) == 3 for current in observed)
    assert observed[-1] == CanonicalMarketState()
    summary = json.loads(next(tmp_path.glob("summary-*.json")).read_text())
    assert summary["code_revision"] == "a" * 40
    token = summary["segment"]
    source = tmp_path / f"source-{token}.sqlite3"
    assert {row["venue_market_id"] for row in SourceJournal(source).records()} == {"318", "319"}
    context = capture_context(summary)
    assert decode_context(context)["schema_version"] == 2
    package = tmp_path / "whole.zip"
    journal = tmp_path / f"capture-{token}.sqlite3"
    archive_journal(journal, package, source_evidence=source, context=context)
    restored = tmp_path / "restore"
    assert restore_archive(package, restored) == LiveJournal(journal).verify()
    assert SourceJournal(restored / "source.sqlite3").records() == SourceJournal(source).records()


def test_full_eligible_reference_scope_uses_bounded_shared_groups_and_preserves_provenance(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch)
    commits: list[int] = []
    original_append = LiveJournal.append_many

    def append_many(self: LiveJournal, events: tuple[RecordedEvent, ...]) -> int:
        revision = original_append(self, events)
        commits.append(len(events))
        return revision

    monkeypatch.setattr(LiveJournal, "append_many", append_many)
    rows = json.loads((repo_root / "config/market_mappings.json").read_bytes())["contracts"]
    identifiers = tuple(
        str(row["susq_market_id"])
        for row in rows
        if row["automation_action"] == "eligible_after_rule_checksum"
    )
    selected = load_capture_markets(identifiers, maximum_markets=224)
    watched = tuple(row for row in load_competition_markets() if row.susq_market_id in identifiers)
    settings = options(repo_root, tmp_path)
    template = settings["catalog"].markets[0]
    settings.update(
        references=selected,
        watchlist=watched,
        catalog=TournamentCatalog(
            "midterm-elections",
            tuple(
                replace(
                    template,
                    market_id=type(template.market_id)(row.susq_market_id),
                    title=row.susq_title,
                )
                for row in watched
            ),
            1,
        ),
    )
    groups: list[tuple[str, ...]] = []

    async def shared(*args: Any, **kwargs: Any) -> StreamResult:
        scope = kwargs["markets"]
        groups.append(tuple(ticker for ticker, _ in scope))
        quote = event().quote
        assert quote is not None
        for _, market in scope:
            kwargs["on_quote"](replace(quote, market=market, venue=Venue.KALSHI), "snapshot")
        await asyncio.sleep(0)
        for _, market in scope:
            kwargs["on_invalidate"](market)
        return StreamResult("kalshi", 1, 1, len(scope), 0, 0, 0, (), None)

    monkeypatch.setattr("susqali.app.competition_connected.run_kalshi_multi_stream", shared)
    report = asyncio.run(capture_competition_connected(**settings))
    assert sorted(len(group) for group in groups) == [20, 50, 50, 50, 50]
    assert {ticker for group in groups for ticker in group} == {
        row.kalshi_ticker for row in selected
    }
    assert report["reference_markets"] == 220
    streams = report["reference_streams"]
    assert isinstance(streams, list) and len(streams) == 225
    summary = json.loads(next(tmp_path.glob("summary-*.json")).read_text())
    assert summary["reference_market_ids"] == list(identifiers)
    assert decode_context(capture_context(summary))["reference_market_ids"] == list(identifiers)
    assert int(str(report["events"])) >= 880
    assert sum(commits) == report["events"]
    assert len(commits) < len(selected) // 4
    assert not report["shadow_ready"] and not report["order_submission_available"]


def test_rotation_and_periodic_evaluation_keep_reference_and_competition_sources_connected(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch, pause=1.1)
    ticks = 0

    def monotonic() -> float:
        nonlocal ticks
        ticks += 61
        return float(ticks)

    monkeypatch.setattr(
        "susqali.app.competition_connected.time", SimpleNamespace(monotonic=monotonic)
    )
    report = asyncio.run(capture_competition_connected(**options(repo_root, tmp_path)))
    assert int(str(report["segments"])) > 1
    assert report["source_records"] == 4
    assert all(
        json.loads(path.read_text())["replay_identical"] for path in tmp_path.glob("summary-*.json")
    )


@pytest.mark.parametrize("mutation", ["code", "references", "catalog"])
def test_invalid_scope_stops_before_starting_feeds(
    repo_root: Path, tmp_path: Path, mutation: str
) -> None:
    arguments = options(repo_root, tmp_path)
    if mutation == "code":
        arguments["code_revision"] = "bad"
    elif mutation == "references":
        arguments["references"] = (replace(arguments["references"][0], susq_market_id="999"),)
    else:
        arguments["watchlist"] = ()
    with pytest.raises(StreamError):
        asyncio.run(capture_competition_connected(**arguments))
    assert not tuple(tmp_path.iterdir())


def test_writer_overload_halts_all_feeds_and_clears_published_state(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch)
    states: list[CanonicalMarketState] = []
    faults: list[bool] = []

    async def burst(*args: Any, **kwargs: Any) -> StreamResult:
        quote = event().quote
        assert quote is not None
        for _ in range(300):
            kwargs["on_quote"](replace(quote, market=kwargs["markets"][0][1]), "snapshot")
        raise AssertionError("unreachable")

    monkeypatch.setattr("susqali.app.competition_connected.run_kalshi_multi_stream", burst)
    with pytest.raises(ExceptionGroup):
        asyncio.run(
            capture_competition_connected(
                **options(repo_root, tmp_path),
                on_state=states.append,
                on_fault=lambda: faults.append(True),
            )
        )
    assert states[-1] == CanonicalMarketState()
    assert faults
    assert not tuple(tmp_path.glob("summary-*.json"))


def test_source_commit_failure_latches_fault_before_returning_to_feed(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch)
    faults: list[bool] = []

    def failed(*args: Any, **kwargs: Any) -> None:
        raise OSError("private storage exception")

    async def source(*args: Any, **kwargs: Any) -> dict[str, object]:
        with pytest.raises(RuntimeError, match=r"^competition_capture_source_failed$"):
            await asyncio.to_thread(
                kwargs["on_source"],
                "susq_connection",
                '{"state":"connected"}',
                event().at,
                "318",
                1,
            )
        assert faults
        raise RuntimeError("source_failure_halts_feed")

    monkeypatch.setattr(SourceJournal, "append_scoped", failed)
    monkeypatch.setattr("susqali.app.competition_connected.run_competition_stream", source)
    with pytest.raises(ExceptionGroup):
        asyncio.run(
            capture_competition_connected(
                **options(repo_root, tmp_path),
                on_fault=lambda: faults.append(True),
            )
        )
    assert not tuple(tmp_path.glob("summary-*.json"))


def test_archive_verification_does_not_pause_durable_state_publication(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch)
    release = threading.Event()
    original = CaptureRotation.finish
    calls = 0
    clock_calls = 0

    def monotonic() -> float:
        nonlocal clock_calls
        clock_calls += 1
        return 0.0 if clock_calls == 1 else 61.0

    def finish(self: CaptureRotation, segment: Segment, at: Any) -> dict[str, object]:
        nonlocal calls
        calls += 1
        if calls == 1:
            assert release.wait(2), "canonical writer waited for archive verification"
        return original(self, segment, at)

    def publish(current: CanonicalMarketState) -> None:
        if len(current.streams) >= 2:
            release.set()

    monkeypatch.setattr(
        "susqali.app.competition_connected.time", SimpleNamespace(monotonic=monotonic)
    )
    monkeypatch.setattr(CaptureRotation, "finish", finish)
    result = asyncio.run(
        capture_competition_connected(
            **options(repo_root, tmp_path),
            on_state=publish,
        )
    )
    assert release.is_set() and result["segments"] == calls


def test_whole_tournament_disconnect_burst_is_durably_drained(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch)
    arguments = options(repo_root, tmp_path)
    watchlist = load_competition_markets()
    template = arguments["catalog"].markets[0]
    arguments["watchlist"] = watchlist
    arguments["catalog"] = TournamentCatalog(
        "midterm-elections",
        tuple(
            replace(
                template,
                market_id=type(template.market_id)(item.susq_market_id),
                title=item.susq_title,
            )
            for item in watchlist
        ),
        1,
    )

    async def burst(*args: Any, **kwargs: Any) -> dict[str, object]:
        # No scheduler yield between two simultaneous whole-tournament faults.
        for _ in range(2):
            for item in watchlist:
                kwargs["on_invalidate"](item.susq_market_id)
        return {"initialization_complete": False}

    monkeypatch.setattr("susqali.app.competition_connected.run_competition_stream", burst)
    report = asyncio.run(capture_competition_connected(**arguments))
    assert report["competition_markets"] == 237
    assert report["segments"] == 1 and not report["order_submission_available"]
    assert all(
        json.loads(path.read_text())["replay_identical"] for path in tmp_path.glob("summary-*.json")
    )


def test_repeated_stale_hints_keep_all_sources_and_each_recovery_transition(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds(repo_root, monkeypatch)

    async def repeated(*args: Any, **kwargs: Any) -> dict[str, object]:
        for _ in range(2):
            kwargs["on_book"](state(repo_root), event().at)
            # More than the queue capacity, without a scheduler yield. These
            # all invalidate the same book, not 400 distinct transitions.
            for _ in range(400):
                kwargs["on_invalidate"]("318")

            def sources() -> None:
                for _ in range(400):
                    kwargs["on_source"](
                        "susq_connection", '{"state":"disconnected"}', event().at, "318", 1
                    )

            await asyncio.to_thread(sources)
        return {"initialization_complete": False}

    monkeypatch.setattr("susqali.app.competition_connected.run_competition_stream", repeated)
    report = asyncio.run(capture_competition_connected(**options(repo_root, tmp_path)))
    assert report["source_records"] == 800
    events = tuple(
        row for path in tmp_path.glob("capture-*.sqlite3") for row in LiveJournal(path).events()
    )
    assert sum(row.kind == "disconnect" and row.venue is Venue.SUSQ for row in events) == 2
    assert (
        sum(
            row.kind == "snapshot" and row.quote is not None and row.quote.venue is Venue.SUSQ
            for row in events
        )
        == 2
    )
    assert not report["order_submission_available"]


def test_canonical_and_archive_do_not_wait_for_default_network_executor(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    started = threading.Event()

    async def competition(*args: Any, **kwargs: Any) -> dict[str, object]:
        kwargs["on_book"](state(repo_root), event().at)
        return {"initialization_complete": True}

    async def reference(*args: Any, **kwargs: Any) -> StreamResult:
        return StreamResult("reference", 0, 0, 0, 0, 0, 0, (), None)

    monkeypatch.setattr("susqali.app.competition_connected.run_competition_stream", competition)
    monkeypatch.setattr("susqali.app.competition_connected.run_kalshi_multi_stream", reference)
    monkeypatch.setattr("susqali.app.competition_connected.probe_polymarket_stream", reference)

    def blocked_network() -> None:
        started.set()
        assert release.wait(3), "durable capture depended on the occupied network executor"

    published = threading.Event()
    original_finish = CaptureRotation.finish

    def publish(current: CanonicalMarketState) -> None:
        if current.streams:
            published.set()

    def finish(self: CaptureRotation, segment: Segment, at: Any) -> dict[str, object]:
        assert published.is_set()
        release.set()
        return original_finish(self, segment, at)

    monkeypatch.setattr(CaptureRotation, "finish", finish)

    async def run() -> dict[str, object]:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        blocked = asyncio.create_task(asyncio.to_thread(blocked_network))
        while not started.is_set():
            await asyncio.sleep(0.001)
        try:
            return await capture_competition_connected(
                **options(repo_root, tmp_path), on_state=publish
            )
        finally:
            release.set()
            await blocked

    report = asyncio.run(run())
    assert release.is_set() and report["segments"] == 1
