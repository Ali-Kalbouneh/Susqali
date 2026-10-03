import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.multi_stream import run_kalshi_multi_stream
from susqali.adapters.streaming import StreamError
from susqali.domain.values import Party
from susqali.operations.secrets import ApiCredential
from tests.integration.test_financial_pipeline import MARKET
from tests.integration.test_websocket_streams import FakeConnector, FakeSocket, VirtualClock
from tests.unit.test_kalshi_multiplex import FIRST, SECOND, frame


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
