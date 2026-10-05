import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.adapters.kalshi import orderbook
from susqali.adapters.kalshi.orderbook import (
    KalshiBookError,
    KalshiBookSyncState,
    KalshiOrderBook,
    SyncFault,
)
from susqali.domain.values import Identifier, Price

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/kalshi"


def test_official_schema_snapshot_and_delta_fixture() -> None:
    snapshot_raw = (FIXTURES / "orderbook_snapshot.json").read_bytes()
    delta_raw = (FIXTURES / "orderbook_delta.json").read_bytes()
    book = KalshiOrderBook.from_snapshot(snapshot_raw)
    updated = book.apply_delta(delta_raw)

    assert (book.sequence, updated.sequence) == (2, 3)
    assert book.sending_timestamp is not None
    assert book.sending_timestamp.isoformat() == "2026-09-29T20:00:00+00:00"
    assert updated.sending_timestamp is not None
    assert updated.sending_timestamp.isoformat() == "2026-09-29T20:00:01+00:00"
    assert book.market_ticker.value == "FED-23DEC-T3.00"
    assert book.best_quote().yes_bid == Price.from_string("0.2200")
    assert book.best_quote().yes_bid_size == Decimal("333.00")
    assert book.best_quote().yes_ask == Price.from_string("0.4400")
    assert book.best_quote().yes_ask_size == Decimal("146.00")
    assert updated.best_quote().yes_bid_size == Decimal("279.00")
    assert book.best_quote().yes_bid_size == Decimal("333.00")  # immutable prior state


def test_snapshot_levels_are_order_independent_and_empty_sides_allowed() -> None:
    raw = json.dumps(
        {
            "type": "orderbook_snapshot",
            "sending_ts_ms": 0,
            "sid": 1,
            "seq": 0,
            "msg": {
                "market_ticker": "DEMO-MKT",
                "market_id": "market-1",
                "yes_dollars_fp": [["0.70", "2.50"], ["0.40", "1.25"]],
                "no_dollars_fp": [],
            },
        }
    )
    book = KalshiOrderBook.from_snapshot(raw)
    quote = book.best_quote()
    assert quote.yes_bid == Price.from_string("0.70")
    assert quote.yes_bid_size == Decimal("2.50")
    assert quote.yes_ask is None and quote.yes_ask_size == Decimal(0)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda raw: raw.replace('"seq":3', '"seq":5'), "sequence"),
        (lambda raw: raw.replace('"sid":2', '"sid":4'), "Subscription"),
        (
            lambda raw: raw.replace(
                '"market_id":"9b0f6b43-5b68-4f9f-9f02-9a2d1b8ac1a1"', '"market_id":"different"'
            ),
            "Market",
        ),
        (lambda raw: raw.replace('"delta_fp":"-54.00"', '"delta_fp":"-400.00"'), "negative depth"),
        (lambda raw: raw.replace('"ts_ms":1790712000000', '"ts_ms":1790712000001'), "timestamps"),
        (lambda raw: raw.replace('"side":"yes"', '"side":"other"'), "side"),
    ],
)
def test_delta_faults_reject_without_mutating_prior_state(
    mutate: Callable[[str], str], message: str
) -> None:
    book = KalshiOrderBook.from_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    raw = (FIXTURES / "orderbook_delta.json").read_text()
    with pytest.raises(KalshiBookError, match=message):
        book.apply_delta(mutate(raw))
    assert book.sequence == 2
    assert book.best_quote().yes_bid_size == Decimal("333.00")


@pytest.mark.parametrize(
    "raw",
    [
        b'{"type":"orderbook_snapshot","type":"orderbook_snapshot"}',
        b'{"type":"orderbook_snapshot","sending_ts_ms":0,"sid":true,"seq":0,"msg":{}}',
        b'{"type":"orderbook_snapshot","sending_ts_ms":0,"sid":1,"seq":0,"extra":0,"msg":{}}',
        b'{"type":"orderbook_snapshot","sending_ts_ms":true,"sid":1,"seq":0,"msg":{}}',
        b'{"type":"orderbook_snapshot","sending_ts_ms":-1,"sid":1,"seq":0,"msg":{}}',
        b'{"type":"orderbook_snapshot","sending_ts_ms":0,"sid":1,"seq":0,"msg":{"market_ticker":"M","market_id":"id","yes_dollars_fp":[["0.5000001","1"]],"no_dollars_fp":[]}}',
        b'{"type":"orderbook_snapshot","sending_ts_ms":0,"sid":1,"seq":0,"msg":{"market_ticker":"M","market_id":"id","yes_dollars_fp":[["0.5","NaN"]],"no_dollars_fp":[]}}',
    ],
)
def test_invalid_snapshot_contracts_fail_closed(raw: bytes) -> None:
    with pytest.raises(KalshiBookError):
        KalshiOrderBook.from_snapshot(raw)


def test_delta_can_add_and_remove_depth_on_both_binary_sides() -> None:
    book = KalshiOrderBook.from_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    base = json.loads((FIXTURES / "orderbook_delta.json").read_text())
    base["msg"].update(price_dollars="0.2200", delta_fp="-333.00", side="yes")
    removed = book.apply_delta(json.dumps(base))
    assert removed.best_quote().yes_bid == Price.from_string("0.0800")
    base["seq"] = 4
    base["msg"].update(price_dollars="0.5400", delta_fp="3.25", side="no")
    added = removed.apply_delta(json.dumps(base))
    assert added.best_quote().yes_ask == Price.from_string("0.4400")
    assert next(
        level for level in added.no_bids if level.price == Price.from_string("0.5400")
    ).size == Decimal("23.25")


@pytest.mark.parametrize(
    "raw",
    [
        b"not-json",
        b"[]",
        b'{"type":"orderbook_snapshot","sending_ts_ms":0,"sid":1,"seq":0,"msg":{},"type":"duplicate"}',
    ],
)
def test_bad_json_and_non_object_messages_fail(raw: bytes) -> None:
    with pytest.raises(KalshiBookError):
        KalshiOrderBook.from_snapshot(raw)


def test_snapshot_and_delta_bounds_and_required_types(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orderbook, "MAX_MESSAGE_BYTES", 2)
    with pytest.raises(KalshiBookError, match="size limit"):
        KalshiOrderBook.from_snapshot(b"{} ")
    monkeypatch.setattr(orderbook, "MAX_MESSAGE_BYTES", 64_000)
    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    raw["msg"]["yes_dollars_fp"] = "not-an-array"
    with pytest.raises(KalshiBookError, match="orderbook side"):
        KalshiOrderBook.from_snapshot(json.dumps(raw))
    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    raw["sid"] = True
    with pytest.raises(KalshiBookError, match="integer"):
        KalshiOrderBook.from_snapshot(json.dumps(raw))


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda raw: raw.replace('"type":"orderbook_snapshot"', '"type":"other"'), "Unexpected"),
        (
            lambda raw: raw.replace(
                '"yes_dollars_fp":[["0.0800","300.00"],["0.2200","333.00"]]',
                '"yes_dollars_fp":[["0.0800"]]',
            ),
            "level",
        ),
        (
            lambda raw: raw.replace(
                '"yes_dollars_fp":[["0.0800","300.00"],["0.2200","333.00"]]',
                '"yes_dollars_fp":[["0.0800","300.00"],["0.0800","2.00"]]',
            ),
            "duplicate",
        ),
        (
            lambda raw: raw.replace(
                '"market_id":"9b0f6b43-5b68-4f9f-9f02-9a2d1b8ac1a1"', '"market_id":"bad id"'
            ),
            "identifier",
        ),
    ],
)
def test_snapshot_schema_and_levels_fail_closed(mutate: Callable[[str], str], message: str) -> None:
    raw = (FIXTURES / "orderbook_snapshot.json").read_text()
    with pytest.raises(KalshiBookError, match=message):
        KalshiOrderBook.from_snapshot(mutate(raw))


@pytest.mark.parametrize(
    ("field", "value"),
    [("ts", "not-a-time"), ("ts", "2026-09-29T20:00:00"), ("ts_ms", True)],
)
def test_delta_timestamp_fields_must_be_well_formed(field: str, value: object) -> None:
    book = KalshiOrderBook.from_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    raw = json.loads((FIXTURES / "orderbook_delta.json").read_text())
    raw["msg"][field] = value
    with pytest.raises(KalshiBookError):
        book.apply_delta(json.dumps(raw))


def test_empty_snapshot_has_no_executable_top_of_book() -> None:
    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    raw["msg"]["yes_dollars_fp"] = []
    raw["msg"]["no_dollars_fp"] = []
    quote = KalshiOrderBook.from_snapshot(json.dumps(raw)).best_quote()
    assert quote.yes_bid is None and quote.yes_bid_size == Decimal(0)
    assert quote.yes_ask is None and quote.yes_ask_size == Decimal(0)


def test_crossed_snapshot_and_delta_fail_closed() -> None:
    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    raw["msg"]["yes_dollars_fp"] = [["0.60", "1"]]
    raw["msg"]["no_dollars_fp"] = [["0.50", "1"]]
    with pytest.raises(KalshiBookError, match="Crossed"):
        KalshiOrderBook.from_snapshot(json.dumps(raw))

    book = KalshiOrderBook.from_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    delta = json.loads((FIXTURES / "orderbook_delta.json").read_text())
    delta["msg"].update(price_dollars="0.6000", delta_fp="1.00", side="yes")
    with pytest.raises(KalshiBookError, match="Crossed"):
        book.apply_delta(json.dumps(delta))
    assert book.sequence == 2


def test_venue_size_bound_is_enforced_without_rounding() -> None:
    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    raw["msg"]["yes_dollars_fp"] = [["0.2200", "999999999999999999.999999"]]
    book = KalshiOrderBook.from_snapshot(json.dumps(raw))
    delta = json.loads((FIXTURES / "orderbook_delta.json").read_text())
    delta["msg"].update(price_dollars="0.2200", delta_fp="0.000001", side="yes")
    with pytest.raises(KalshiBookError, match="size bound"):
        book.apply_delta(json.dumps(delta))
    assert book.best_quote().yes_bid_size == Decimal("999999999999999999.999999")


def test_sync_state_invalidates_on_gap_and_recovers_only_on_snapshot() -> None:
    ticker = Identifier("FED-23DEC-T3.00")
    awaiting = KalshiBookSyncState(ticker)
    assert awaiting.resnapshot_required and awaiting.usable_book is None
    assert awaiting.accept_delta(b"malformed") == awaiting  # gated before parsing
    with pytest.raises(KalshiBookError, match="desynchronized"):
        awaiting.get_snapshot_request(1)

    synced = awaiting.accept_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    assert synced.synchronized and synced.fault is None
    assert synced.usable_book is not None

    gap = json.loads((FIXTURES / "orderbook_delta.json").read_text())
    gap["seq"] = 4
    rejected = synced.accept_delta(json.dumps(gap))
    assert rejected.resnapshot_required
    assert rejected.fault == SyncFault.DELTA_REJECTED
    assert rejected.usable_book is None
    assert rejected.book == synced.book  # last good snapshot retained, but unusable
    assert rejected.get_snapshot_request(9) == {
        "id": 9,
        "cmd": "update_subscription",
        "params": {
            "sid": 2,
            "market_tickers": [ticker.value],
            "action": "get_snapshot",
        },
    }
    with pytest.raises(KalshiBookError, match="request identifier"):
        rejected.get_snapshot_request(-1)

    # Even a now-contiguous delta cannot heal the gap; only a replacement snapshot can.
    still_waiting = rejected.accept_delta((FIXTURES / "orderbook_delta.json").read_bytes())
    assert still_waiting == rejected
    recovered = rejected.accept_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    assert recovered.synchronized and recovered.usable_book is not None
    resumed = recovered.accept_delta((FIXTURES / "orderbook_delta.json").read_bytes())
    assert resumed.synchronized and resumed.usable_book is not None
    assert resumed.usable_book.sequence == 3


def test_sync_state_wrong_market_snapshot_is_rejected() -> None:
    wrong_ticker = Identifier("OTHER-MARKET")
    state = KalshiBookSyncState(wrong_ticker)
    rejected = state.accept_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    assert not rejected.synchronized
    assert rejected.fault == SyncFault.SNAPSHOT_REJECTED
    assert rejected.usable_book is None


def test_live_snapshot_without_sending_time_is_valid_but_degraded() -> None:
    from datetime import UTC, date, datetime

    from susqali.adapters.normalize import from_kalshi_book
    from susqali.domain.events import SourceStatus
    from susqali.domain.values import MarketKey, Office, Party

    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    del raw["sending_ts_ms"]
    book = KalshiOrderBook.from_snapshot(json.dumps(raw))
    received = datetime(2026, 10, 1, 12, tzinfo=UTC)
    market = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
    quote = from_kalshi_book(book, market=market, received_timestamp=received)
    assert book.sending_timestamp is None
    assert quote.status is SourceStatus.DEGRADED
    assert not quote.is_fresh(received, 5000)


def test_snapshot_refresh_request_identity_preserves_original_book() -> None:
    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    before = KalshiOrderBook.from_snapshot(json.dumps(raw))
    raw["id"] = 2
    assert KalshiOrderBook.from_snapshot(json.dumps(raw)) == before


@pytest.mark.parametrize("request_id", [None, True, "2", 2.0, 0, -1, 1_000_001])
def test_invalid_snapshot_request_identity_rejected(request_id: object) -> None:
    raw = json.loads((FIXTURES / "orderbook_snapshot.json").read_text())
    raw["id"] = request_id
    with pytest.raises(KalshiBookError, match="request identity"):
        KalshiOrderBook.from_snapshot(json.dumps(raw))


def test_request_identity_is_not_permitted_on_delta() -> None:
    raw = json.loads((FIXTURES / "orderbook_delta.json").read_text())
    raw["id"] = 2
    book = KalshiOrderBook.from_snapshot((FIXTURES / "orderbook_snapshot.json").read_bytes())
    with pytest.raises(KalshiBookError, match="request identity"):
        book.apply_delta(json.dumps(raw))
