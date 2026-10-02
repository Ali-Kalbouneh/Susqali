import asyncio
import json
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.stream import run_kalshi_stream
from susqali.adapters.streaming import (
    StreamError,
    _NoRedirectConnect,
    commit_source,
    connect_readonly,
    message_object,
)
from susqali.adapters.susq.realtime import RealtimeSession
from susqali.adapters.susq.stream import run_susq_stream
from susqali.operations.secrets import ApiCredential
from tests.integration.test_financial_pipeline import MARKET
from tests.unit.test_susq_realtime import session_payload
from tests.unit.test_susq_stream import TID, batch, state


def test_cancelled_source_commit_drains_before_capture_can_finish() -> None:
    started, release, committed = threading.Event(), threading.Event(), threading.Event()

    def observer(*args: Any) -> None:
        started.set()
        assert release.wait(2)
        committed.set()

    async def run() -> None:
        task = asyncio.create_task(commit_source(observer, "snapshot", "{}", datetime.now(UTC), 1))
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and not committed.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert committed.is_set()

    asyncio.run(run())


class VirtualClock:
    value = 0.0

    def monotonic(self) -> float:
        return self.value

    async def sleep(self, duration: float) -> None:
        self.value += duration


class FakeSocket:
    def __init__(self, messages: Sequence[str | Exception], timer: VirtualClock) -> None:
        self.messages = iter(messages)
        self.timer = timer
        self.sent: list[str] = []

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def recv(self) -> str:
        self.timer.value += 0.25
        raw = next(self.messages, TimeoutError())
        if isinstance(raw, Exception):
            raise raw
        return raw


class FakeConnector:
    def __init__(self, sockets: list[FakeSocket]) -> None:
        self.sockets = iter(sockets)
        self.connections = 0
        self.urls: list[str] = []

    @asynccontextmanager
    async def __call__(self, url: str, headers: dict[str, str]) -> AsyncIterator[FakeSocket]:
        self.urls.append(url)
        self.connections += 1
        yield next(self.sockets)


def kalshi_messages(repo_root: Path) -> list[str]:
    fixture = repo_root / "tests/fixtures/kalshi"
    return [
        json.dumps({"type": "subscribed", "msg": {"channel": "orderbook_delta", "sid": 1}}),
        (fixture / "orderbook_snapshot.json").read_text(),
        (fixture / "orderbook_delta.json").read_text(),
    ]


def test_kalshi_network_path_normalizes_snapshot_delta_and_recovers_disconnect(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    messages = kalshi_messages(repo_root)
    sockets = [
        FakeSocket([*messages, StreamError("connection_lost")], timer),
        FakeSocket(messages, timer),
    ]
    connector = FakeConnector(sockets)
    result = asyncio.run(
        run_kalshi_stream(
            KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
            ticker="FED-23DEC-T3.00",
            market=MARKET,
            duration_seconds=4,
            connector=connector,
            sleeper=timer.sleep,
        )
    )
    assert result.connections == 2 and result.snapshots == 2 and result.updates == 2
    assert result.failures == 1
    assert result.quotes[0].event_id != result.quotes[2].event_id
    for socket in sockets:
        assert json.loads(socket.sent[0])["params"]["channels"] == ["orderbook_delta"]
    assert all(url.startswith("wss://api.elections.kalshi.com/") for url in connector.urls)


@pytest.mark.parametrize(
    "kind", ["gap", "subscription", "error", "unknown", "timeout", "malformed"]
)
def test_kalshi_faults_force_fresh_subscription(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    messages = kalshi_messages(repo_root)
    if kind == "gap":
        raw = json.loads(messages[-1])
        raw["seq"] += 3
        messages[-1] = json.dumps(raw)
    elif kind == "subscription":
        messages = [json.dumps({"type": "subscribed", "msg": {"channel": "fill"}})]
    elif kind == "error":
        messages = [json.dumps({"type": "error", "msg": {"msg": "private-server-error"}})]
    elif kind == "unknown":
        messages = [json.dumps({"type": "fill"})]
    elif kind == "timeout":
        messages = []
    elif kind == "malformed":
        messages = ["not-json"]
    connector = FakeConnector([FakeSocket(messages, timer) for _ in range(3)])
    sources: list[tuple[str, str | bytes, int]] = []
    result = asyncio.run(
        run_kalshi_stream(
            KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
            ticker="FED-23DEC-T3.00",
            market=MARKET,
            duration_seconds=20,
            connector=connector,
            sleeper=timer.sleep,
            on_source=lambda kind, raw, at, epoch: sources.append((kind, raw, epoch)),
        )
    )
    assert result.failures == 3
    assert "private-server-error" not in json.dumps(result.summary())
    assert result.last_fault is not None

    if kind == "gap":
        assert [kind for kind, _, _ in sources] == ["kalshi_snapshot", "kalshi_delta"] * 3
        assert all(
            json.loads(raw)["seq"] == json.loads(messages[-1])["seq"]
            for kind, raw, _ in sources
            if kind == "kalshi_delta"
        )
        assert len(result.quotes) == 3  # Gap frames are retained but never become quotes.
    else:
        assert not sources


def susq_join_reply(status: str = "ok") -> str:
    return json.dumps(
        {
            "topic": f"realtime:tournament:{TID}:market:318",
            "event": "phx_reply",
            "ref": "1",
            "payload": {"status": status},
        }
    )


def test_susq_network_join_initial_rest_heartbeat_gap_and_recovery(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.susq.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    raw = batch()
    raw["delivery"] = {"revision": 10, "previousRevision": 9}
    topic = f"realtime:tournament:{TID}:market:318"
    broadcast = json.dumps(
        {
            "topic": topic,
            "event": "broadcast",
            "payload": {"event": "market_batch", "payload": raw},
        },
        default=str,
    )
    # Decimal values need actual JSON numbers on this venue.
    raw["books"] = []
    broadcast = json.dumps(
        {"topic": topic, "event": "broadcast", "payload": {"event": "market_batch", "payload": raw}}
    )
    heartbeat = json.dumps(
        {"topic": "phoenix", "event": "phx_reply", "ref": "2", "payload": {"status": "ok"}}
    )
    socket = FakeSocket([susq_join_reply(), heartbeat, broadcast, broadcast], timer)
    session = RealtimeSession.parse(json.dumps(session_payload()).encode())
    reads = []

    def detail() -> Any:
        reads.append(1)
        return state(repo_root).detail

    result = asyncio.run(
        run_susq_stream(
            ApiCredential("synthetic"),
            slug="midterm-elections",
            market_id="318",
            expected_title=state(repo_root).detail.title,
            market=MARKET,
            duration_seconds=3,
            connector=FakeConnector([socket]),
            sleeper=timer.sleep,
            clock=lambda: datetime(2026, 10, 1, 12, tzinfo=UTC),
            session_loader=lambda _: session,
            identity_loader=lambda *_: TID,
            detail_loader=detail,
        )
    )
    assert result.subscriptions == 1 and result.snapshots >= 1 and result.updates == 2
    assert len(reads) >= 2
    assert result.failures == 0
    assert json.loads(socket.sent[0])["event"] == "phx_join"
    assert json.loads(socket.sent[1])["event"] == "heartbeat"


@pytest.mark.parametrize(
    "event", ["join_error", "broadcast_error", "dirty", "wrong_topic", "heartbeat_error"]
)
def test_susq_network_failure_and_dirty_resync_are_fail_closed(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.susq.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    topic = f"realtime:tournament:{TID}:market:318"
    if event == "join_error":
        messages = [susq_join_reply("error")]
    elif event == "heartbeat_error":
        messages = [
            susq_join_reply(),
            json.dumps(
                {
                    "topic": "phoenix",
                    "event": "phx_reply",
                    "ref": "2",
                    "payload": {"status": "error"},
                }
            ),
        ]
    elif event == "wrong_topic":
        messages = [susq_join_reply(), json.dumps({"topic": "user:private", "event": "broadcast"})]
    else:
        messages = [
            susq_join_reply(),
            json.dumps(
                {
                    "topic": topic,
                    "event": "broadcast",
                    "payload": {"event": "book_dirty" if event == "dirty" else "private-event"},
                }
            ),
        ]
    session = RealtimeSession.parse(json.dumps(session_payload()).encode())
    connector = FakeConnector([FakeSocket(messages, timer) for _ in range(3)])
    result = asyncio.run(
        run_susq_stream(
            ApiCredential("synthetic"),
            slug="midterm-elections",
            market_id="318",
            expected_title=state(repo_root).detail.title,
            market=MARKET,
            duration_seconds=8,
            connector=connector,
            sleeper=timer.sleep,
            clock=lambda: datetime(2026, 10, 1, 12, tzinfo=UTC),
            session_loader=lambda _: session,
            identity_loader=lambda *_: TID,
            detail_loader=lambda: state(repo_root).detail,
        )
    )
    if event == "dirty":
        assert result.resyncs == 1 and result.failures == 0
    else:
        assert result.failures >= 1


@pytest.mark.parametrize("raw", ["[]", "not-json", '{"a":1,"a":2}', "x" * 1000001])
def test_stream_message_boundary_rejects_ambiguous_inputs(raw: str) -> None:
    with pytest.raises(StreamError):
        message_object(raw)


def test_redirect_and_invalid_duration_are_rejected() -> None:
    assert isinstance(
        _NoRedirectConnect("wss://test.invalid").process_redirect(ValueError("secret")), Exception
    )
    assert connect_readonly("wss://test.invalid", {}) is not None
    with pytest.raises(StreamError):
        asyncio.run(
            run_kalshi_stream(
                KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
                ticker="x",
                market=MARKET,
                duration_seconds=0,
            )
        )
