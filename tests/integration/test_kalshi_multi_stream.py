import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.multi_stream import run_kalshi_multi_stream
from susqali.adapters.kalshi.multiplex import KalshiBookMultiplexer
from susqali.adapters.streaming import StreamError, epoch_ms
from susqali.domain.values import Party
from susqali.operations.secrets import ApiCredential
from susqali.storage.source import SourceJournal
from tests.integration.test_financial_pipeline import MARKET, NOW
from tests.integration.test_websocket_streams import FakeConnector, FakeSocket, VirtualClock
from tests.unit.test_kalshi_multiplex import FIRST, SECOND, frame


class RefreshSocket(FakeSocket):
    def __init__(self, repo_root: Path, timer: VirtualClock, fault: str = "") -> None:
        super().__init__([], timer)
        self.repo_root, self.fault = repo_root, fault
        self.sequence = 1

    def snapshot(self, ticker: Any, request_id: int | None = None) -> dict[str, Any]:
        self.sequence += 1
        value: dict[str, Any] = json.loads(
            frame(self.repo_root, snapshot=True, sequence=self.sequence, ticker=ticker)
        )
        value["sending_ts_ms"] = epoch_ms(NOW + timedelta(seconds=self.timer.value))
        if request_id is not None:
            value["id"] = request_id
        return value

    async def send(self, message: str) -> None:
        await super().send(message)
        request = json.loads(message)
        if request["cmd"] == "subscribe":
            self.messages = iter(
                [
                    json.dumps(
                        {"type": "subscribed", "msg": {"channel": "orderbook_delta", "sid": 2}}
                    ),
                    json.dumps(self.snapshot(FIRST)),
                    json.dumps(self.snapshot(SECOND)),
                ]
            )
            return
        first, second = self.snapshot(FIRST, request["id"]), self.snapshot(SECOND, request["id"])
        replies = [first, second]
        if self.fault == "missing":
            replies = []
        elif self.fault == "partial":
            replies = [first]
        elif self.fault == "wrong_id":
            first["id"] += 10
        elif self.fault == "gap":
            first["seq"] += 1
        elif self.fault == "duplicate":
            replies = [first, {**first, "seq": second["seq"]}]
        elif self.fault == "wrong_ticker":
            first["msg"]["market_ticker"] = "UNSUBSCRIBED"
        elif self.fault == "late":
            self.timer.value += 3
        elif self.fault == "no_clock":
            first.pop("sending_ts_ms")
            second.pop("sending_ts_ms")
        self.messages = iter(json.dumps(value) for value in replies)


def test_quiet_books_refresh_on_same_connection_with_durable_real_clock(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.multi_stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    socket = RefreshSocket(repo_root, timer)
    journal = SourceJournal(tmp_path / "source.sqlite3")
    trace: list[str] = []

    def source(market: Any) -> Any:
        def commit(kind: str, raw: str | bytes, at: Any, connection: int) -> None:
            journal.append(kind, raw, at, market, connection)
            trace.append("source")

        return commit

    def publish(*args: Any) -> None:
        assert trace[-1] == "source"
        trace.append("quote")

    result = asyncio.run(
        run_kalshi_multi_stream(
            KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
            markets=(
                (FIRST.value, MARKET),
                (SECOND.value, replace(MARKET, party=Party.REPUBLICAN)),
            ),
            duration_seconds=12,
            connector=FakeConnector([socket]),
            source_for_market=source,
            on_quote=publish,
            sleeper=timer.sleep,
            clock=lambda: NOW + timedelta(seconds=timer.value),
        )
    )
    requests = [json.loads(raw) for raw in socket.sent][1:]
    assert requests and all(
        request["cmd"] == "update_subscription"
        and request["params"]
        == {"sids": [2], "market_tickers": [FIRST.value, SECOND.value], "action": "get_snapshot"}
        for request in requests
    )
    assert result.connections == 1 and result.failures == 0 and result.snapshots > 2
    assert journal.verify()[0] == result.snapshots
    replay = KalshiBookMultiplexer((FIRST, SECOND))
    for record in journal.records():
        replay.accept(str(record["body"]), snapshot=True)
    assert replay.sequence == result.snapshots + 1
    assert not result.quotes[0].is_fresh(NOW + timedelta(seconds=12), 5000)
    assert result.quotes[-1].is_fresh(NOW + timedelta(seconds=timer.value), 5000)


@pytest.mark.parametrize(
    "fault", ["missing", "partial", "wrong_id", "gap", "duplicate", "wrong_ticker", "late"]
)
def test_refresh_failure_invalidates_whole_subscription_and_reconnects(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.multi_stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    invalid: list[Any] = []
    result = asyncio.run(
        run_kalshi_multi_stream(
            KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
            markets=(
                (FIRST.value, MARKET),
                (SECOND.value, replace(MARKET, party=Party.REPUBLICAN)),
            ),
            duration_seconds=30,
            connector=FakeConnector([RefreshSocket(repo_root, timer, fault) for _ in range(3)]),
            sleeper=timer.sleep,
            on_invalidate=invalid.append,
        )
    )
    assert result.connections == result.failures == result.resyncs == 3
    assert len(invalid) == 8


def test_refresh_without_real_sending_clock_stays_degraded(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.multi_stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    result = asyncio.run(
        run_kalshi_multi_stream(
            KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
            markets=(
                (FIRST.value, MARKET),
                (SECOND.value, replace(MARKET, party=Party.REPUBLICAN)),
            ),
            duration_seconds=8,
            connector=FakeConnector([RefreshSocket(repo_root, timer, "no_clock")]),
            sleeper=timer.sleep,
            clock=lambda: NOW + timedelta(seconds=timer.value),
        )
    )
    assert result.failures == 0
    assert not result.quotes[-1].is_fresh(result.quotes[-1].received_timestamp, 5000)


@pytest.mark.parametrize(
    ("parameter", "value"),
    [
        ("snapshot_interval_seconds", True),
        ("snapshot_interval_seconds", 0),
        ("snapshot_interval_seconds", 61),
        ("snapshot_timeout_seconds", True),
        ("snapshot_timeout_seconds", 0),
        ("snapshot_timeout_seconds", 11),
    ],
)
def test_refresh_configuration_is_bounded_before_network_access(parameter: str, value: Any) -> None:
    arguments: dict[str, Any] = {parameter: value}
    with pytest.raises(StreamError, match="scope_invalid"):
        asyncio.run(
            run_kalshi_multi_stream(
                KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
                markets=((FIRST.value, MARKET),),
                **arguments,
            )
        )


def test_shared_network_commits_interleaved_sources_before_publication_and_reconnects(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.multi_stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    acknowledgement = json.dumps(
        {"type": "subscribed", "msg": {"channel": "orderbook_delta", "sid": 2}}
    )
    snapshots = [
        frame(repo_root, snapshot=True, sequence=i + 2, ticker=ticker)
        for i, ticker in enumerate((FIRST, SECOND))
    ]
    delta = frame(repo_root, snapshot=False, sequence=4, ticker=FIRST)
    gap = frame(repo_root, snapshot=False, sequence=6, ticker=SECOND)
    sockets = [
        FakeSocket([acknowledgement, *snapshots, delta, gap], timer),
        FakeSocket([acknowledgement, *snapshots], timer),
    ]
    trace: list[str] = []
    invalid: list[Any] = []

    def source(*args: Any) -> None:
        trace.append("source")

    def quote(*args: Any) -> None:
        assert trace[-1] == "source"
        assert args[0].sequence is None and args[1] == "snapshot"
        trace.append("quote")

    result = asyncio.run(
        run_kalshi_multi_stream(
            KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
            markets=(
                (FIRST.value, MARKET),
                (SECOND.value, replace(MARKET, party=Party.REPUBLICAN)),
            ),
            duration_seconds=4,
            connector=FakeConnector(sockets),
            sleeper=timer.sleep,
            source_for_market=lambda market: source,
            on_quote=quote,
            on_invalidate=invalid.append,
        )
    )
    assert result.connections == 2 and result.snapshots == 4 and result.updates == 1
    assert result.failures == 1
    assert len(invalid) >= 4
    for socket in sockets:
        assert json.loads(socket.sent[0])["params"]["market_tickers"] == [FIRST.value, SECOND.value]


def test_storage_failure_escapes_reconnect_loop(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.multi_stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    socket = FakeSocket([frame(repo_root, snapshot=True, sequence=2, ticker=FIRST)], timer)
    invalid: list[Any] = []

    def source(*args: Any) -> None:
        raise RuntimeError("recording_failed")

    with pytest.raises(RuntimeError, match="recording_failed"):
        asyncio.run(
            run_kalshi_multi_stream(
                KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
                markets=((FIRST.value, MARKET),),
                duration_seconds=4,
                connector=FakeConnector([socket]),
                source_for_market=lambda market: source,
                on_invalidate=invalid.append,
            )
        )
    assert invalid == [MARKET]


def test_invalid_scope_rejected_before_connect() -> None:
    with pytest.raises(StreamError):
        asyncio.run(
            run_kalshi_multi_stream(
                KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
                markets=(("invalid ticker", MARKET),),
            )
        )


@pytest.mark.parametrize(
    "fault", ["channel", "sid", "ack_missing", "ticker_type", "unknown", "timeout"]
)
def test_protocol_faults_invalidate_and_bound_recovery(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.multi_stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    acknowledgement: dict[str, Any] = {
        "type": "subscribed",
        "msg": {"channel": "orderbook_delta", "sid": 2},
    }
    snapshot = json.loads(frame(repo_root, snapshot=True, sequence=2, ticker=FIRST))
    messages = [json.dumps(acknowledgement), json.dumps(snapshot)]
    if fault == "channel":
        acknowledgement["msg"]["channel"] = "user_fills"
        messages = [json.dumps(acknowledgement)]
    elif fault == "sid":
        acknowledgement["msg"]["sid"] = 9
        messages = [json.dumps(acknowledgement), json.dumps(snapshot)]
    elif fault == "ack_missing":
        messages = [json.dumps(snapshot)]
    elif fault == "ticker_type":
        snapshot["msg"]["market_ticker"] = []
        messages = [json.dumps(acknowledgement), json.dumps(snapshot)]
    elif fault == "unknown":
        messages = ['{"type":"error"}']
    else:
        messages = []
    invalid: list[Any] = []
    result = asyncio.run(
        run_kalshi_multi_stream(
            KalshiCredentials(ApiCredential("synthetic"), ed25519.Ed25519PrivateKey.generate()),
            markets=((FIRST.value, MARKET),),
            duration_seconds=30,
            connector=FakeConnector([FakeSocket(messages, timer) for _ in range(3)]),
            sleeper=timer.sleep,
            on_invalidate=invalid.append,
        )
    )
    assert result.failures == result.connections == 3
    assert not result.quotes and invalid == [MARKET] * 4
