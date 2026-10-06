import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from susqali.adapters.polymarket.book import PolymarketBookError, parse_book
from susqali.adapters.polymarket.stream import market_messages, run_polymarket_stream
from susqali.adapters.public_http import PublicEndpoint, PublicReadError, PublicResponse
from susqali.adapters.streaming import StreamError, StreamResult
from susqali.app.cli import main
from susqali.app.polymarket_stream import probe_polymarket_stream
from susqali.domain.values import Identifier
from tests.integration.test_financial_pipeline import MARKET
from tests.integration.test_websocket_streams import FakeConnector, FakeSocket, VirtualClock

TOKEN = Identifier("123")
CONDITION = Identifier("0x" + "a" * 64)


def book(timestamp: str = "1790712000000") -> dict[str, object]:
    return {
        "event_type": "book",
        "market": CONDITION.value,
        "asset_id": TOKEN.value,
        "timestamp": timestamp,
        "hash": "synthetic",
        "bids": [{"price": "0.42", "size": "12.5"}],
        "asks": [{"price": "0.46", "size": "5"}],
    }


def run(
    monkeypatch: pytest.MonkeyPatch, messages: list[list[str | Exception]], duration: int = 4
) -> tuple[StreamResult, list[FakeSocket]]:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.polymarket.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    sockets = [FakeSocket(items, timer) for items in messages]
    result = asyncio.run(
        run_polymarket_stream(
            token_id=TOKEN,
            condition_id=CONDITION,
            market=MARKET,
            duration_seconds=duration,
            connector=FakeConnector(sockets),
            sleeper=timer.sleep,
            clock=lambda: datetime(2026, 9, 29, tzinfo=UTC),
        )
    )
    return result, sockets


def test_raw_book_array_updates_duplicates_and_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, sockets = run(
        monkeypatch, [[json.dumps([book()]), json.dumps(book()), json.dumps(book("1790712001000"))]]
    )
    assert result.snapshots == 1 and result.updates == 1 and len(result.quotes) == 2
    assert result.subscriptions == 1 and result.failures == 0
    assert result.quotes[0].bid_size == Decimal("12.5")
    assert json.loads(sockets[0].sent[0]) == {
        "assets_ids": ["123"],
        "type": "market",
    }


@pytest.mark.parametrize(
    "raw", ["[]", "null", "[1]", '{"x":1,"x":2}', "{", json.dumps([{}] * 129), "x" * 1000001]
)
def test_bad_frames_are_rejected(raw: str) -> None:
    with pytest.raises(StreamError):
        market_messages(raw)


def test_bytes_frame_and_nonbook_parser_rejection() -> None:
    assert market_messages(json.dumps(book()).encode())[0]["event_type"] == "book"
    raw = {**book(), "event_type": "price_change"}
    with pytest.raises(PolymarketBookError):
        parse_book(json.dumps(raw), expected_token_id=TOKEN)


@pytest.mark.parametrize(
    "kind",
    [
        "change",
        "regression",
        "condition",
        "token",
        "unknown",
        "tick",
        "resolved",
        "best",
        "trade",
        "badchanges",
        "malformed",
        "pong",
        "disconnect",
    ],
)
def test_faults_reconnect_with_fresh_snapshot(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    event: dict[str, object] = dict(book())
    if kind == "change":
        event = {
            "event_type": "price_change",
            "market": CONDITION.value,
            "price_changes": [{"asset_id": TOKEN.value}],
        }
    elif kind == "regression":
        event = book("1790711999000")
    elif kind == "condition":
        event["market"] = "0x" + "b" * 64
    elif kind == "token":
        event["asset_id"] = "456"
    elif kind == "unknown":
        event["event_type"] = "order"
    elif kind in ("tick", "resolved", "best"):
        event["event_type"] = {
            "tick": "tick_size_change",
            "resolved": "market_resolved",
            "best": "best_bid_ask",
        }[kind]
    elif kind == "trade":
        event.update(event_type="last_trade_price", asset_id="456")
    elif kind == "badchanges":
        event.update(event_type="price_change", price_changes=[])
    raw: str | Exception = json.dumps(event)
    if kind == "malformed":
        raw = "invalid-json"
    elif kind == "pong":
        raw = "PONG"
    elif kind == "disconnect":
        raw = OSError("synthetic-private-error")
    result, _ = run(monkeypatch, [[json.dumps(book()), raw], [json.dumps(book())]])
    assert (
        result.connections == (1 if kind in ("tick", "resolved") else 2)
        and result.snapshots == (1 if kind in ("tick", "resolved") else 2)
        and result.failures == (0 if kind in ("change", "best") else 1)
    )
    assert "synthetic-private-error" not in json.dumps(result.summary())


def test_trade_never_refreshes_book(monkeypatch: pytest.MonkeyPatch) -> None:
    event = {"event_type": "last_trade_price", "market": CONDITION.value, "asset_id": TOKEN.value}
    result, _ = run(monkeypatch, [[json.dumps(book()), json.dumps(event)]])
    assert len(result.quotes) == 1 and result.failures == 0


def test_heartbeat_success_and_missing_pong(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each fake recv advances 0.25 seconds, so PONG follows the 10-second PING.
    result, sockets = run(
        monkeypatch, [[json.dumps(book()), *([TimeoutError()] * 40), "PONG"]], duration=19
    )
    assert "PING" in sockets[0].sent and result.failures == 0
    result, _ = run(monkeypatch, [[json.dumps(book())], [json.dumps(book())]], duration=23)
    assert result.failures == 1 and result.connections == 2


def test_initial_timeout_and_identity_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = run(monkeypatch, [[], [json.dumps(book())]], duration=13)
    assert result.failures == 1 and result.snapshots == 1
    with pytest.raises(StreamError):
        asyncio.run(
            run_polymarket_stream(
                token_id=Identifier("nonnumeric"), condition_id=CONDITION, market=MARKET
            )
        )
    with pytest.raises(StreamError):
        asyncio.run(
            run_polymarket_stream(
                token_id=TOKEN, condition_id=CONDITION, market=MARKET, duration_seconds=0
            )
        )


class MetadataTransport:
    def __init__(self, status: int = 200, change: str | None = None) -> None:
        self.status, self.change = status, change

    def get(self, endpoint: object, identifier: str) -> PublicResponse:
        assert identifier == "1280801"
        payload = {
            "id": "1280801",
            "conditionId": CONDITION.value,
            "question": "Will the Democratic Party win the AL-02 House seat?",
            "clobTokenIds": '["123","456"]',
            "outcomes": '["Yes","No"]',
            "active": True,
            "closed": False,
            "enableOrderBook": True,
        }
        if self.change:
            payload[self.change] = "unexpected"
        return PublicResponse(self.status, json.dumps(payload).encode())


def test_metadata_gates_and_public_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mock = AsyncMock(return_value=StreamResult("polymarket", 1, 1, 1, 0, 0, 0, (), None))
    monkeypatch.setattr("susqali.app.polymarket_stream.run_polymarket_stream", mock)
    result = asyncio.run(probe_polymarket_stream(duration_seconds=1, transport=MetadataTransport()))
    assert result.venue == "polymarket" and mock.call_args.kwargs["token_id"] == TOKEN
    for transport in (
        MetadataTransport(403),
        MetadataTransport(change="id"),
        MetadataTransport(change="question"),
    ):
        with pytest.raises(PublicReadError):
            asyncio.run(probe_polymarket_stream(duration_seconds=1, transport=transport))
    monkeypatch.setattr("susqali.app.cli.probe_polymarket_stream", AsyncMock(return_value=result))
    assert main(["probe-polymarket-stream", "--duration", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["streams"][0]["mapping_approved"] is False


def test_sibling_changes_are_ignored_and_target_changes_resnapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.polymarket.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    sibling = {
        "event_type": "price_change",
        "market": CONDITION.value,
        "price_changes": [{"asset_id": "456"}],
    }
    target = {**sibling, "price_changes": [{"asset_id": "456"}, {"asset_id": "123"}]}
    sockets = [
        FakeSocket([json.dumps(book()), json.dumps(sibling), json.dumps(target)], timer),
        FakeSocket([json.dumps(book())], timer),
    ]
    result = asyncio.run(
        run_polymarket_stream(
            token_id=TOKEN,
            condition_id=CONDITION,
            sibling_token_id=Identifier("456"),
            market=MARKET,
            duration_seconds=4,
            connector=FakeConnector(sockets),
            sleeper=timer.sleep,
        )
    )
    assert result.snapshots == 2 and result.resyncs == 1 and result.failures == 0
    with pytest.raises(StreamError):
        asyncio.run(
            run_polymarket_stream(
                token_id=TOKEN, condition_id=CONDITION, sibling_token_id=TOKEN, market=MARKET
            )
        )


def test_conflicting_equal_timestamp_and_decimal_json_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = {**book(), "hash": "changed"}
    result, _ = run(monkeypatch, [[json.dumps(book()), json.dumps(event)], [json.dumps(book())]])
    assert result.failures == 1 and result.snapshots == 2
    raw = json.dumps(book()).replace('"0.42"', "0.42")
    result, _ = run(monkeypatch, [[raw], [json.dumps(book())]])
    assert result.failures == 1 and result.snapshots == 1


@pytest.mark.parametrize("field", ["active", "closed", "enableOrderBook", "outcomes"])
def test_metadata_state_and_explicit_labels_required(field: str) -> None:
    with pytest.raises(PublicReadError):
        asyncio.run(
            probe_polymarket_stream(duration_seconds=1, transport=MetadataTransport(change=field))
        )


def test_identified_public_client_preserves_get_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager
    from typing import Any

    from susqali.adapters.public_http import _fetch

    class Opener:
        @contextmanager
        def open(self, request: Any, timeout: float) -> Any:
            assert request.get_method() == "GET"
            assert request.get_header("User-agent") == "Susqali/0.1 (read-only research)"
            yield SimpleNamespace(status=200, read=lambda _: b"{}")

    monkeypatch.setattr(
        "susqali.adapters.public_http.urllib.request.build_opener", lambda *_: Opener()
    )
    assert _fetch("https://gamma-api.polymarket.com/markets/1280801", 1, 100).status == 200


def test_resnapshot_budget_is_explicit_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    change = {
        "event_type": "price_change",
        "market": CONDITION.value,
        "price_changes": [{"asset_id": TOKEN.value}],
    }
    messages: list[list[str | Exception]] = [
        [json.dumps(book()), json.dumps(change)] for _ in range(30)
    ]
    result, _ = run(monkeypatch, messages, duration=100)
    assert result.connections == 30 and result.resyncs == 30 and result.failures == 0
    assert result.last_fault == "polymarket_resnapshot_budget_exhausted"


def test_invalid_wrapped_frame_and_sibling_identity() -> None:
    with pytest.raises(StreamError):
        market_messages('{"event_type":"book"},"extra":1')
    with pytest.raises(StreamError):
        asyncio.run(
            run_polymarket_stream(
                token_id=TOKEN,
                condition_id=CONDITION,
                sibling_token_id=Identifier("invalid"),
                market=MARKET,
            )
        )


class RecoveryTransport:
    def __init__(self, timer: VirtualClock, responses: list[PublicResponse | Exception]) -> None:
        self.timer = timer
        self.responses = iter(responses)
        self.calls: list[float] = []

    def get(self, endpoint: PublicEndpoint, identifier: str) -> PublicResponse:
        assert endpoint is PublicEndpoint.POLYMARKET_BOOK and identifier == TOKEN.value
        self.calls.append(self.timer.value)
        value = next(self.responses)
        if isinstance(value, Exception):
            raise value
        return value


def rest_response(timestamp: str, **changes: object) -> PublicResponse:
    value = {key: val for key, val in book(timestamp).items() if key != "event_type"}
    value.update(changes)
    return PublicResponse(200, json.dumps(value).encode())


def hint(timestamp: str, kind: str = "price_change") -> str:
    return json.dumps(
        {
            "event_type": kind,
            "market": CONDITION.value,
            "timestamp": timestamp,
            **(
                {"price_changes": [{"asset_id": TOKEN.value}]}
                if kind == "price_change"
                else {"asset_id": TOKEN.value}
            ),
        }
    )


@pytest.mark.parametrize("kind", ["price_change", "best_bid_ask"])
def test_continuous_recovery_keeps_socket_and_preserves_source_clocks(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.polymarket.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    # The REST snapshot covers an older frame already buffered on this socket.
    messages = [
        json.dumps(book()),
        hint("1790712001000", kind),
        json.dumps(book("1790712000500")),
        json.dumps(book("1790712002000")),
    ]
    transport = RecoveryTransport(timer, [rest_response("1790712001000")])
    sources: list[str] = []
    invalidations: list[int] = []
    socket = FakeSocket(messages, timer)
    result = asyncio.run(
        run_polymarket_stream(
            token_id=TOKEN,
            condition_id=CONDITION,
            market=MARKET,
            continuous=True,
            duration_seconds=4,
            connector=FakeConnector([socket]),
            book_transport=transport,
            on_source=lambda kind, *_: sources.append(kind),
            on_invalidate=lambda: invalidations.append(len(sources)),
            clock=lambda: datetime(2026, 9, 29, tzinfo=UTC),
            sleeper=timer.sleep,
        )
    )
    assert result.connections == 1 and result.subscriptions == 1 and result.failures == 0
    assert result.snapshots == 2 and result.updates == 1 and result.resyncs == 1
    assert len(result.quotes) == 3 and result.quotes[1].event_timestamp == datetime(
        2026, 9, 29, 20, 0, 1, tzinfo=UTC
    )
    assert sources == [
        "polymarket_book",
        "polymarket_hint",
        "polymarket_rest",
        "polymarket_book",
        "polymarket_book",
    ]
    assert invalidations[0] == 2


@pytest.mark.parametrize(
    "response",
    [
        PublicResponse(503, b""),
        PublicReadError("network_unavailable"),
        PublicResponse(200, b"{}"),
        rest_response("1790712001000", market="0x" + "b" * 64),
        rest_response("1790712001000", asset_id="456"),
    ],
)
def test_failed_continuous_snapshot_invalidates_and_reconnects(
    monkeypatch: pytest.MonkeyPatch, response: PublicResponse | Exception
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.polymarket.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    transport = RecoveryTransport(timer, [response])
    result = asyncio.run(
        run_polymarket_stream(
            token_id=TOKEN,
            condition_id=CONDITION,
            market=MARKET,
            continuous=True,
            duration_seconds=4,
            connector=FakeConnector(
                [
                    FakeSocket([json.dumps(book()), hint("1790712001000")], timer),
                    FakeSocket([json.dumps(book("1790712002000"))], timer),
                ]
            ),
            book_transport=transport,
            sleeper=timer.sleep,
        )
    )
    assert result.connections == 2 and result.failures == 1
    assert len(result.quotes) == 2 and result.snapshots == 2


def test_recovery_rate_bound_coalesces_hints_without_reconnecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.polymarket.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    transport = RecoveryTransport(
        timer, [rest_response("1790712001000"), rest_response("1790712004000")]
    )
    result = asyncio.run(
        run_polymarket_stream(
            token_id=TOKEN,
            condition_id=CONDITION,
            market=MARKET,
            continuous=True,
            duration_seconds=4,
            connector=FakeConnector(
                [
                    FakeSocket(
                        [json.dumps(book()), *[hint(f"179071200{i}000") for i in range(1, 5)]],
                        timer,
                    )
                ]
            ),
            book_transport=transport,
            sleeper=timer.sleep,
        )
    )
    assert result.connections == 1 and result.failures == 0 and result.resyncs == 4
    assert len(transport.calls) == 2 and transport.calls[1] - transport.calls[0] >= 1
    assert result.snapshots == 3


@pytest.mark.parametrize("recovers", [True, False])
def test_reporting_lag_stays_invalid_until_authoritative_refresh_or_timeout(
    monkeypatch: pytest.MonkeyPatch, recovers: bool
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.polymarket.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    responses: list[PublicResponse | Exception] = (
        [rest_response("1790712000000"), rest_response("1790712001000")]
        if recovers
        else [rest_response("1790712000000")] * 6
    )
    transport = RecoveryTransport(timer, responses)
    result = asyncio.run(
        run_polymarket_stream(
            token_id=TOKEN,
            condition_id=CONDITION,
            market=MARKET,
            continuous=True,
            duration_seconds=8,
            connector=FakeConnector(
                [
                    FakeSocket([json.dumps(book()), hint("1790712001000")], timer),
                    FakeSocket([json.dumps(book("1790712002000"))], timer),
                ]
            ),
            book_transport=transport,
            sleeper=timer.sleep,
        )
    )
    assert result.failures == (0 if recovers else 1)
    assert result.connections == (1 if recovers else 2)
    assert len(result.quotes) == 2
    assert result.quotes[1].event_timestamp > result.quotes[0].event_timestamp


def test_periodic_public_snapshot_refreshes_quiet_book_with_source_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.polymarket.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    transport = RecoveryTransport(
        timer, [rest_response("1790712002000"), rest_response("1790712004000")]
    )
    sources: list[str] = []
    socket = FakeSocket([json.dumps(book())], timer)
    result = asyncio.run(
        run_polymarket_stream(
            token_id=TOKEN,
            condition_id=CONDITION,
            market=MARKET,
            continuous=True,
            duration_seconds=5,
            snapshot_refresh_seconds=2,
            connector=FakeConnector([socket]),
            book_transport=transport,
            on_source=lambda kind, *_: sources.append(kind),
            clock=lambda: datetime(2026, 9, 29, 20, 0, 5, tzinfo=UTC),
            sleeper=timer.sleep,
        )
    )
    assert result.connections == 1 and result.failures == 0
    assert transport.calls == [2, 4]
    assert result.snapshots == 3
    assert [q.event_timestamp.second for q in result.quotes] == [0, 2, 4]
    assert all(q.received_timestamp.second == 5 for q in result.quotes)
    assert sources == ["polymarket_book", "polymarket_rest", "polymarket_rest"]


@pytest.mark.parametrize("interval", [0, 61, True])
def test_periodic_snapshot_refresh_rejects_invalid_policy(interval: int) -> None:
    with pytest.raises(StreamError, match="polymarket_snapshot_refresh_invalid"):
        asyncio.run(
            run_polymarket_stream(
                token_id=TOKEN,
                condition_id=CONDITION,
                market=MARKET,
                snapshot_refresh_seconds=interval,
            )
        )
