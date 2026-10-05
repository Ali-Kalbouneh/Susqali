import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any, cast

import pytest

from susqali.adapters.public_http import PublicReadError
from susqali.adapters.streaming import StreamError
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.competition_stream import run_competition_stream
from susqali.adapters.susq.readonly import TournamentMarketDetail
from susqali.adapters.susq.realtime import RealtimeSession
from susqali.operations.secrets import ApiCredential
from tests.unit.test_susq_multiplex import mux
from tests.unit.test_susq_realtime import session_payload
from tests.unit.test_susq_stream import TID, batch, state


async def fast_sleep(duration: float) -> None:
    await asyncio.sleep(0.02 if duration == 20 else 0.001)


class Socket:
    def __init__(self, fault: str | None = None) -> None:
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.fault = fault
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        item = json.loads(raw)
        self.sent.append(item)
        if item["event"] == "heartbeat" and self.fault == "heartbeat":
            return
        reply = {
            "topic": item["topic"],
            "ref": item["ref"],
            "event": "phx_reply",
            "payload": {"status": "ok"},
        }
        if item["event"] == "phx_join":
            if self.fault == "rejected":
                reply["payload"] = {"status": "error", "reason": "private-server-body"}
            elif self.fault == "wrong_scope":
                reply["topic"] = "realtime:tournament:wrong:market:318"
            elif self.fault == "unknown_ref":
                reply["ref"] = "unknown"
            elif self.fault == "no_reply":
                return
            elif self.fault == "message":
                reply["event"] = "account_batch"
            elif self.fault == "early":
                reply = {
                    "event": "broadcast",
                    "topic": item["topic"],
                    "payload": {"event": "market_batch", "payload": batch()},
                }
            elif self.fault == "bad_topic":
                self.queue.put_nowait(json.dumps(reply))
                reply = {
                    "event": "broadcast",
                    "topic": "realtime:other:318",
                    "payload": {"event": "market_batch", "payload": batch()},
                }
        self.queue.put_nowait(json.dumps(reply, default=float))

    async def recv(self) -> str:
        return await self.queue.get()


class Connector:
    def __init__(self, fault: str | None = None) -> None:
        self.fault = fault
        self.sockets: list[Socket] = []

    @asynccontextmanager
    async def __call__(self, url: str, headers: dict[str, str]) -> AsyncIterator[Socket]:
        assert headers == {} and url.startswith("wss://")
        if self.fault == "connect":
            raise OSError("private-connect-error")
        socket = Socket(self.fault)
        self.sockets.append(socket)
        yield socket


def arguments(repo_root: Path) -> dict[str, Any]:
    subject = mux(repo_root)
    catalog = TournamentCatalog("midterm-elections", tuple(subject.markets.values()), 1)
    first = state(repo_root).detail

    def detail(identifier: str) -> TournamentMarketDetail:
        row = subject.markets[identifier]
        return replace(
            first,
            market_id=row.market_id,
            exchanges=(replace(first.exchanges[0], exchange_id=row.exchanges[0].exchange_id),),
        )

    return dict(
        credential=ApiCredential("synthetic"),
        catalog=catalog,
        tournament_id=TID,
        session_loader=lambda c: RealtimeSession.parse(json.dumps(session_payload()).encode()),
        detail_loader=detail,
        clock=lambda: datetime(2026, 10, 1, 12, tzinfo=UTC),
        duration_seconds=1,
        sleeper=fast_sleep,
    )


def test_two_markets_share_socket_token_and_keep_receiving_while_refreshing(
    repo_root: Path,
) -> None:
    options = arguments(repo_root)
    connector = Connector()
    observations: list[TournamentMarketDetail] = []
    invalid: list[str] = []
    sent = False

    def observe(book: Any, at: datetime) -> None:
        nonlocal sent
        observations.append(book.detail)
        if not sent and book.detail.market_id.value == "318":
            sent = True
            raw = batch()
            connector.sockets[0].queue.put_nowait(
                json.dumps(
                    {
                        "topic": f"realtime:tournament:{TID}:market:318",
                        "event": "broadcast",
                        "payload": {"event": "market_batch", "payload": raw},
                    },
                    default=float,
                )
            )

    result = asyncio.run(
        run_competition_stream(
            **options, connector=connector, on_book=observe, on_invalidate=invalid.append
        )
    )
    assert result["initialization_complete"] and result["subscribed_markets"] == 2
    assert result["updates"] == 1 and not result["failed_market_ids"]
    assert len(connector.sockets) == 1
    assert {b.market_id.value for b in observations} == {"318", "319"}
    assert set(invalid) == {"318", "319"}
    assert any(m["event"] == "heartbeat" for m in connector.sockets[0].sent)
    assert not result["order_submission_available"] and not result["shadow_ready"]


@pytest.mark.parametrize(
    "fault",
    [
        "rejected",
        "wrong_scope",
        "unknown_ref",
        "message",
        "early",
        "bad_topic",
        "heartbeat",
        "connect",
        "detail",
    ],
)
def test_faults_invalidate_shard_and_never_leak_private_errors(repo_root: Path, fault: str) -> None:
    options = arguments(repo_root)
    if fault == "detail":

        def fail(identifier: str) -> TournamentMarketDetail:
            raise ValueError("private-detail-body")

        options["detail_loader"] = fail
    invalid: list[str] = []
    result = asyncio.run(
        run_competition_stream(**options, connector=Connector(fault), on_invalidate=invalid.append)
    )
    assert result["failed_market_ids"] == ["318", "319"]
    assert result["permanent_failed_market_ids"] == (["318", "319"] if fault == "detail" else [])
    assert set(invalid) == {"318", "319"}
    assert "private" not in json.dumps(result)
    expected = {
        "rejected": "competition_subscription_rejected",
        "wrong_scope": "competition_reply_scope_mismatch",
        "unknown_ref": "competition_reply_unexpected",
        "message": "competition_message_unexpected",
        "early": "competition_message_before_subscription",
        "bad_topic": "competition_topic_scope_mismatch",
        "heartbeat": "competition_heartbeat_unacknowledged",
    }.get(fault)
    if expected is not None:
        assert cast(dict[str, int], result["fault_counts"])[expected] == 1


def test_near_expiry_token_is_rejected_before_opening_socket(repo_root: Path) -> None:
    options = arguments(repo_root)
    options["clock"] = lambda: datetime(2026, 10, 1, 15, tzinfo=UTC)
    connector = Connector()
    with pytest.raises(StreamError, match="near_expiry"):
        asyncio.run(run_competition_stream(**options, connector=connector))
    assert not connector.sockets


@pytest.mark.parametrize("reason", ["competition_broadcast_invalid", "private-server-secret"])
def test_socket_reason_counters_only_export_fixed_labels(repo_root: Path, reason: str) -> None:
    @asynccontextmanager
    async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[Socket]:
        if url.startswith("wss://"):
            raise StreamError(reason)
        yield Socket()

    result = asyncio.run(run_competition_stream(**arguments(repo_root), connector=connect))
    faults = cast(dict[str, int], result["fault_counts"])
    assert faults["socket_unavailable"] == 1
    assert "private" not in json.dumps(result)
    if reason == "competition_broadcast_invalid":
        assert faults[reason] == 1
    else:
        assert faults == {"socket_unavailable": 1}


def test_full_237_market_catalog_is_initialized_with_bounded_shared_sockets(
    repo_root: Path,
) -> None:
    options = arguments(repo_root)
    template = options["catalog"].markets[0]
    rows = tuple(
        replace(
            template,
            market_id=type(template.market_id)(str(i)),
            exchanges=(
                replace(template.exchanges[0], exchange_id=type(template.market_id)(str(1000 + i))),
            ),
        )
        for i in range(1, 238)
    )
    options["catalog"] = TournamentCatalog("midterm-elections", rows, 3)
    prototype = state(repo_root).detail

    def detail(identifier: str) -> TournamentMarketDetail:
        row = rows[int(identifier) - 1]
        return replace(
            prototype,
            market_id=row.market_id,
            exchanges=(replace(prototype.exchanges[0], exchange_id=row.exchanges[0].exchange_id),),
        )

    options["detail_loader"] = detail
    calls: list[ApiCredential] = []
    original = cast(Callable[[ApiCredential], RealtimeSession], options["session_loader"])

    def token(credential: ApiCredential) -> RealtimeSession:
        calls.append(credential)
        return original(credential)

    options["session_loader"] = token
    connector = Connector()
    result = asyncio.run(run_competition_stream(**options, connector=connector))
    assert result["initialization_complete"] and result["initialized_markets"] == 237
    assert result["subscribed_markets"] == 237 and len(connector.sockets) == 10
    assert len(calls) == 1
    assert all(sum(m["event"] == "phx_join" for m in s.sent) <= 25 for s in connector.sockets)


def test_private_join_work_is_bounded_until_acknowledged_across_sockets(repo_root: Path) -> None:
    options = arguments(repo_root)
    template = options["catalog"].markets[0]
    rows = tuple(
        replace(template, market_id=type(template.market_id)(str(i))) for i in range(1, 101)
    )
    options["catalog"] = TournamentCatalog("midterm-elections", rows, 1)
    prototype = state(repo_root).detail
    options["detail_loader"] = lambda identifier: replace(
        prototype, market_id=type(template.market_id)(identifier)
    )
    outstanding = 0
    maximum = 0

    class DelayedSocket(Socket):
        def __init__(self) -> None:
            super().__init__()
            self.pending: set[str] = set()

        async def send(self, raw: str) -> None:
            nonlocal outstanding, maximum
            item = json.loads(raw)
            if item["event"] == "phx_join":
                self.pending.add(item["ref"])
                outstanding += 1
                maximum = max(maximum, outstanding)
                assert len(self.pending) == 1
                assert outstanding <= 4
            await super().send(raw)

        async def recv(self) -> str:
            nonlocal outstanding
            raw = await super().recv()
            item = json.loads(raw)
            if item["topic"] != "phoenix":
                await asyncio.sleep(0.003)
                self.pending.remove(item["ref"])
                outstanding -= 1
            return raw

    @asynccontextmanager
    async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[DelayedSocket]:
        yield DelayedSocket()

    result = asyncio.run(run_competition_stream(**options, connector=connect))
    assert result["initialization_complete"]
    assert result["subscribed_markets"] == 100
    assert 1 <= maximum <= 4 and outstanding == 0


def test_gap_arriving_during_bootstrap_discards_that_rest_read(repo_root: Path) -> None:
    async def run() -> dict[str, object]:
        options = arguments(repo_root)
        loader = cast(Callable[[str], TournamentMarketDetail], options["detail_loader"])
        connector = Connector()
        loop = asyncio.get_running_loop()
        released = Event()
        reads: list[str] = []

        def detail(identifier: str) -> TournamentMarketDetail:
            reads.append(identifier)
            if identifier == "318" and reads.count(identifier) == 1:
                raw = json.dumps(
                    {
                        "topic": f"realtime:tournament:{TID}:market:318",
                        "event": "broadcast",
                        "payload": {
                            "event": "market_batch",
                            "payload": {
                                "delivery": {"revision": 2, "previousRevision": 1},
                                "resyncRequired": True,
                            },
                        },
                    }
                )
                loop.call_soon_threadsafe(connector.sockets[0].queue.put_nowait, raw)
                assert released.wait(1)
            return loader(identifier)

        options["detail_loader"] = detail
        result = await run_competition_stream(
            **options, connector=connector, on_invalidate=lambda identifier: released.set()
        )
        assert reads.count("318") == 2
        return result

    result = asyncio.run(run())
    assert result["initialization_complete"]
    assert result["rest_snapshots_superseded"] == 1


def test_busy_market_initializes_by_replaying_complete_batches_during_rest(repo_root: Path) -> None:
    async def run() -> dict[str, object]:
        options = arguments(repo_root)
        loader = cast(Callable[[str], TournamentMarketDetail], options["detail_loader"])
        connector = Connector()
        loop = asyncio.get_running_loop()
        received = Event()
        invalidations = 0
        reads: list[str] = []
        observations: list[TournamentMarketDetail] = []

        def invalid(identifier: str) -> None:
            nonlocal invalidations
            invalidations += 1
            if invalidations == 2:
                received.set()

        def detail(identifier: str) -> TournamentMarketDetail:
            reads.append(identifier)
            if identifier == "318" and reads.count(identifier) == 1:
                for revision in (6, 7):
                    raw = batch()
                    raw["delivery"] = {"revision": revision, "previousRevision": revision - 1}
                    raw["books"][0]["asOf"]["sequence"] = revision + 5
                    message = json.dumps(
                        {
                            "topic": f"realtime:tournament:{TID}:market:318",
                            "event": "broadcast",
                            "payload": {"event": "market_batch", "payload": raw},
                        },
                        default=float,
                    )
                    loop.call_soon_threadsafe(connector.sockets[0].queue.put_nowait, message)
                assert received.wait(1)
            return loader(identifier)

        options["detail_loader"] = detail
        result = await run_competition_stream(
            **options,
            connector=connector,
            on_invalidate=invalid,
            on_book=lambda book, at: observations.append(book.detail),
        )
        assert reads.count("318") == 1
        current = next(row for row in observations if row.market_id.value == "318")
        assert current.exchanges[0].as_of is not None
        assert current.exchanges[0].as_of.sequence == 12
        return result

    result = asyncio.run(run())
    assert result["initialization_complete"]
    assert result["rest_snapshots_replayed"] == 1 and result["rest_snapshots_superseded"] == 0


@pytest.mark.parametrize("duration", [301, 1200, 1800])
def test_longer_whole_tournament_observation_keeps_socket_failures_closed(
    repo_root: Path, duration: int
) -> None:
    options = arguments(repo_root)
    options["duration_seconds"] = duration
    result = asyncio.run(run_competition_stream(**options, connector=Connector("connect")))
    assert result["failed_market_ids"] == ["318", "319"]
    assert not result["initialization_complete"]


@pytest.mark.parametrize("duration", [True, 0, 1801, 86401])
def test_whole_tournament_observation_remains_strictly_bounded(
    repo_root: Path, duration: int
) -> None:
    options = arguments(repo_root)
    options["duration_seconds"] = duration
    with pytest.raises(StreamError):
        asyncio.run(run_competition_stream(**options, connector=Connector()))


def test_subscription_timeout_fails_closed(repo_root: Path) -> None:
    counter = 0

    def monotonic() -> float:
        nonlocal counter
        counter += 1
        return float(counter)

    result = asyncio.run(
        run_competition_stream(
            **arguments(repo_root), connector=Connector("no_reply"), monotonic=monotonic
        )
    )
    assert result["failed_market_ids"] == ["318", "319"]
    assert cast(dict[str, int], result["fault_counts"])["competition_subscription_timeout"] == 1


def test_default_detail_reader_uses_scoped_rest(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = arguments(repo_root)
    loader = cast(Callable[[str], TournamentMarketDetail], options.pop("detail_loader"))
    calls: list[tuple[str, str]] = []

    def scoped(
        transport: Any, slug: str, identifier: str, title: str, **kwargs: Any
    ) -> TournamentMarketDetail:
        calls.append((slug, identifier))
        return loader(identifier)

    monkeypatch.setattr("susqali.adapters.susq.competition_stream.scoped_detail", scoped)
    result = asyncio.run(run_competition_stream(**options, connector=Connector()))
    assert result["initialization_complete"]
    assert calls == [("midterm-elections", "318"), ("midterm-elections", "319")]


@pytest.mark.parametrize("always_fail", [False, True])
def test_transient_read_retry_is_bounded_and_does_not_disable_other_market(
    repo_root: Path, always_fail: bool
) -> None:
    options = arguments(repo_root)
    original = cast(Callable[[str], TournamentMarketDetail], options["detail_loader"])
    attempts: list[str] = []
    counter = 0.0

    def monotonic() -> float:
        nonlocal counter
        counter = min(counter + 0.1, 10)
        return counter

    def detail(identifier: str) -> TournamentMarketDetail:
        attempts.append(identifier)
        if identifier == "318" and (always_fail or attempts.count(identifier) == 1):
            raise PublicReadError("private-transport-body")
        return original(identifier)

    options["detail_loader"] = detail
    result = asyncio.run(
        run_competition_stream(**options, connector=Connector(), monotonic=monotonic)
    )
    assert result["initialized_markets"] == (1 if always_fail else 2)
    assert result["failed_market_ids"] == (["318"] if always_fail else [])
    assert attempts.count("318") == (3 if always_fail else 2)
    assert result["fault_counts"] == {"rest_transport_unavailable": 3 if always_fail else 1}
    assert "private" not in json.dumps(result)


def test_transient_market_recovers_after_three_failures_and_cooldown(repo_root: Path) -> None:
    options = arguments(repo_root)
    original = cast(Callable[[str], TournamentMarketDetail], options["detail_loader"])
    attempts: list[str] = []
    ticks = 0.0

    def monotonic() -> float:
        nonlocal ticks
        ticks += 10
        return ticks

    def detail(identifier: str) -> TournamentMarketDetail:
        attempts.append(identifier)
        if identifier == "318" and attempts.count(identifier) <= 3:
            raise PublicReadError("network_unavailable")
        return original(identifier)

    options["detail_loader"] = detail
    result = asyncio.run(
        run_competition_stream(**options, connector=Connector(), monotonic=monotonic)
    )
    assert result["initialization_complete"] and not result["failed_market_ids"]
    assert result["rest_retry_cycles"] == 1
    assert result["fault_counts"] == {"rest_transport_unavailable": 3}
    assert attempts.count("318") >= 4 and "319" in attempts


def test_continuous_service_reconnects_and_rebootstraps_after_disconnect(repo_root: Path) -> None:
    options = arguments(repo_root)
    options["continuous"] = True
    loader = cast(Callable[[str], TournamentMarketDetail], options["detail_loader"])
    reads: list[str] = []
    connector = Connector()
    attempts = 0
    invalid: list[str] = []

    def detail(identifier: str) -> TournamentMarketDetail:
        reads.append(identifier)
        return loader(identifier)

    @asynccontextmanager
    async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[Socket]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("private-disconnect")
        async with connector(url, headers) as socket:
            yield socket

    options["detail_loader"] = detail
    result = asyncio.run(
        run_competition_stream(**options, connector=connect, on_invalidate=invalid.append)
    )
    assert result["connections"] == 2 and attempts == 2
    assert result["initialization_complete"] and not result["failed_market_ids"]
    assert result["fault_counts"] == {"socket_unavailable": 1}
    assert reads == ["318", "319"]
    assert invalid == ["318", "319", "318", "319"]
    assert not result["order_submission_available"]


def test_continuous_service_renews_shared_token_before_reconnecting(repo_root: Path) -> None:
    options = arguments(repo_root)
    options["continuous"] = True
    now = datetime(2026, 10, 1, 12, tzinfo=UTC)
    tokens = 0
    connector = Connector()

    def token(credential: ApiCredential) -> RealtimeSession:
        nonlocal tokens
        tokens += 1
        payload = session_payload()
        if tokens > 1:
            payload["expiresAt"] = "2026-10-01T18:00:00Z"
        return RealtimeSession.parse(json.dumps(payload).encode())

    @asynccontextmanager
    async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[Socket]:
        nonlocal now
        if now.hour == 12:
            now = datetime(2026, 10, 1, 15, tzinfo=UTC)
            raise OSError("private-disconnect")
        async with connector(url, headers) as socket:
            yield socket

    options["clock"] = lambda: now
    options["session_loader"] = token
    result = asyncio.run(run_competition_stream(**options, connector=connect))
    assert result["token_renewals"] == 1 and tokens == 2
    assert result["initialization_complete"]


@pytest.mark.parametrize("continuous", [1, None, "yes"])
def test_continuous_flag_requires_explicit_boolean(repo_root: Path, continuous: object) -> None:
    options = arguments(repo_root)
    options["continuous"] = continuous
    with pytest.raises(StreamError):
        asyncio.run(run_competition_stream(**options, connector=Connector()))


def test_source_failure_stops_all_feeds_before_applying_broadcast(repo_root: Path) -> None:
    connector = Connector()
    options = arguments(repo_root)
    observed: list[int | None] = []
    queued = False

    def book(state: Any, at: datetime) -> None:
        nonlocal queued
        observed.append(state.revision)
        if not queued:
            queued = True
            connector.sockets[0].queue.put_nowait(
                json.dumps(
                    {
                        "topic": f"realtime:tournament:{TID}:market:318",
                        "event": "broadcast",
                        "payload": {"event": "market_batch", "payload": batch()},
                    },
                    default=float,
                )
            )

    def source(kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int) -> None:
        if kind == "susq_batch":
            raise ValueError("private-storage-failure")

    with pytest.raises(ExceptionGroup) as caught:
        asyncio.run(
            run_competition_stream(**options, connector=connector, on_book=book, on_source=source)
        )
    assert "private-storage-failure" not in str(caught.value)
    assert all(revision is None for revision in observed)


def test_broadcast_is_durably_saved_before_book_callback(repo_root: Path, tmp_path: Path) -> None:
    from susqali.storage.source import SourceJournal

    connector = Connector()
    journal = SourceJournal(tmp_path / "source.sqlite3")
    options = arguments(repo_root)
    queued = False
    revisions: list[int] = []

    def observe(state: Any, at: datetime) -> None:
        nonlocal queued
        if not queued:
            queued = True
            connector.sockets[0].queue.put_nowait(
                json.dumps(
                    {
                        "topic": f"realtime:tournament:{TID}:market:318",
                        "event": "broadcast",
                        "payload": {"event": "market_batch", "payload": batch()},
                    },
                    default=float,
                )
            )
        if state.revision is not None:
            assert sum(row["kind"] == "susq_batch" for row in journal.records()) == 1
            revisions.append(state.revision)

    def source(kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int) -> None:
        journal.append_scoped(kind, raw, at, identifier, connection)

    result = asyncio.run(
        run_competition_stream(**options, connector=connector, on_source=source, on_book=observe)
    )
    assert result["initialization_complete"] and revisions
    records = SourceJournal(journal.path).records()
    assert next(row for row in records if row["kind"] == "susq_batch")["venue_market_id"] == "318"
    assert {
        json.loads(str(row["body"]))["state"] for row in records if row["kind"] == "susq_connection"
    } == {"connected", "disconnected"}


def test_shutdown_waits_for_rest_source_callback_before_disconnection(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    options = arguments(repo_root)
    loader = cast(Callable[[str], TournamentMarketDetail], options.pop("detail_loader"))
    completed: list[str] = []

    def scoped(
        transport: Any, slug: str, identifier: str, title: str, **kwargs: Any
    ) -> TournamentMarketDetail:
        time.sleep(1.05)
        kwargs["on_source"]("susq_rest", "{}", kwargs["clock"](), kwargs["connection"])
        return loader(identifier)

    def source(kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int) -> None:
        completed.append(kind)

    monkeypatch.setattr("susqali.adapters.susq.competition_stream.scoped_detail", scoped)
    asyncio.run(run_competition_stream(**options, connector=Connector(), on_source=source))
    assert "susq_rest" in completed
    assert completed.index("susq_rest") < completed.index("susq_connection", 2)


def test_slow_source_keeps_heartbeat_acknowledgements_and_rest_barrier(repo_root: Path) -> None:
    released = Event()
    entered = Event()
    sources: list[datetime] = []
    publications: list[str] = []
    heartbeats = 0

    class BusySocket(Socket):
        async def send(self, raw: str) -> None:
            nonlocal heartbeats
            await super().send(raw)
            item = json.loads(raw)
            if item["event"] == "phx_join" and item["topic"].endswith(":318"):
                for _ in range(2):
                    self.queue.put_nowait(
                        json.dumps(
                            {
                                "topic": item["topic"],
                                "event": "broadcast",
                                "payload": {"event": "market_batch", "payload": batch()},
                            },
                            default=float,
                        )
                    )
            if item["event"] == "heartbeat":
                heartbeats += 1
                if heartbeats == 3:
                    released.set()

    @asynccontextmanager
    async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[BusySocket]:
        yield BusySocket()

    options = arguments(repo_root)
    loader = cast(Callable[[str], TournamentMarketDetail], options["detail_loader"])

    def detail(identifier: str) -> TournamentMarketDetail:
        if identifier == "318":
            assert entered.wait(1)
        return loader(identifier)

    def source(kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int) -> None:
        if kind == "susq_batch":
            entered.set()
            assert released.wait(1)
            assert "318" not in publications
            sources.append(at)

    def publish(book: Any, at: datetime) -> None:
        if book.detail.market_id.value == "318":
            assert len(sources) == 2
        publications.append(book.detail.market_id.value)

    options["detail_loader"] = detail
    result = asyncio.run(
        run_competition_stream(
            **options,
            connector=connect,
            on_source=source,
            on_book=publish,
        )
    )
    assert result["initialization_complete"] and result["updates"] == 2
    assert heartbeats >= 3 and not result["fault_counts"]
    assert sources == [options["clock"](), options["clock"]()]


@pytest.mark.parametrize("padding", ["", "x" * 20000], ids=["count", "bytes"])
def test_source_overflow_retains_accepted_frames_then_fails_closed(
    repo_root: Path, padding: str
) -> None:
    recorded: list[str] = []

    class BurstSocket(Socket):
        async def send(self, raw: str) -> None:
            await super().send(raw)
            item = json.loads(raw)
            if item["event"] == "phx_join" and item["topic"].endswith(":318"):
                for index in range(300):
                    self.queue.put_nowait(
                        json.dumps(
                            {
                                "topic": item["topic"],
                                "event": "broadcast",
                                "payload": {
                                    "event": "market_batch",
                                    "payload": {"index": index, "padding": padding},
                                },
                            }
                        )
                    )

    @asynccontextmanager
    async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[BurstSocket]:
        yield BurstSocket()

    def source(kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int) -> None:
        if kind == "susq_batch":
            recorded.append(str(raw))

    result = asyncio.run(
        run_competition_stream(
            **arguments(repo_root),
            connector=connect,
            on_source=source,
        )
    )
    assert [json.loads(raw)["payload"]["payload"]["index"] for raw in recorded] == list(
        range(len(recorded))
    )
    if padding:
        assert sum(len(raw.encode()) for raw in recorded[:-1]) <= 1_048_576
        assert sum(len(raw.encode()) for raw in recorded) > 1_048_576
    else:
        assert len(recorded) == 257
    assert result["failed_market_ids"] == ["318", "319"]
    assert cast(dict[str, int], result["fault_counts"])["competition_source_buffer_overflow"] == 1
    assert not result["shadow_ready"] and not result["order_submission_available"]


def test_cancel_drains_accepted_raw_frames_before_disconnect(repo_root: Path) -> None:
    async def run() -> None:
        entered = Event()
        released = Event()
        records: list[str] = []

        class BufferedSocket(Socket):
            async def send(self, raw: str) -> None:
                await super().send(raw)
                item = json.loads(raw)
                if item["event"] == "phx_join" and item["topic"].endswith(":318"):
                    for _ in range(2):
                        self.queue.put_nowait(
                            json.dumps(
                                {
                                    "topic": item["topic"],
                                    "event": "broadcast",
                                    "payload": {"event": "market_batch", "payload": batch()},
                                },
                                default=float,
                            )
                        )

        @asynccontextmanager
        async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[BufferedSocket]:
            yield BufferedSocket()

        def source(
            kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int
        ) -> None:
            if kind == "susq_batch":
                entered.set()
                assert released.wait(1)
                records.append(kind)
            elif kind == "susq_connection" and json.loads(raw)["state"] == "disconnected":
                records.append("disconnected")

        task = asyncio.create_task(
            run_competition_stream(
                **arguments(repo_root),
                connector=connect,
                on_source=source,
            )
        )
        async with asyncio.timeout(1):
            while not entered.is_set():
                await asyncio.sleep(0.001)
        task.cancel()
        released.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert records == ["susq_batch", "susq_batch", "disconnected", "disconnected"]

    asyncio.run(run())


@pytest.mark.parametrize("drain_seconds", [30, 0.05], ids=["drained", "drain_timeout"])
def test_normal_deadline_applies_accepted_prefix_before_disconnect(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, drain_seconds: float
) -> None:
    monkeypatch.setattr(
        "susqali.adapters.susq.competition_stream._NORMAL_DRAIN_SECONDS", drain_seconds
    )

    async def run() -> None:
        entered = Event()
        released = Event()
        records: list[str] = []

        class BufferedSocket(Socket):
            async def send(self, raw: str) -> None:
                await super().send(raw)
                item = json.loads(raw)
                if item["event"] == "phx_join" and item["topic"].endswith(":318"):
                    for _ in range(2):
                        self.queue.put_nowait(
                            json.dumps(
                                {
                                    "topic": item["topic"],
                                    "event": "broadcast",
                                    "payload": {"event": "market_batch", "payload": batch()},
                                },
                                default=float,
                            )
                        )

        @asynccontextmanager
        async def connect(url: str, headers: dict[str, str]) -> AsyncIterator[BufferedSocket]:
            yield BufferedSocket()

        def source(
            kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int
        ) -> None:
            if kind == "susq_batch":
                entered.set()
                assert released.wait(2)
                records.append(kind)
            elif kind == "susq_connection" and json.loads(raw)["state"] == "disconnected":
                records.append("disconnected")

        async def release_after_deadline() -> None:
            await asyncio.sleep(1.1)
            assert entered.is_set()
            released.set()

        release_task = asyncio.create_task(release_after_deadline())
        result = await run_competition_stream(
            **arguments(repo_root), connector=connect, on_source=source
        )
        await release_task
        if drain_seconds == 30:
            assert result["updates"] == 2
            assert not result["fault_counts"]
        else:
            assert result["updates"] == 0
            assert result["fault_counts"] == {"source_shutdown_unprocessed": 1}
            assert result["failed_market_ids"] == ["318", "319"]
        assert records == ["susq_batch", "susq_batch", "disconnected", "disconnected"]

    asyncio.run(run())
