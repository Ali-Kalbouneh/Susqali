import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.adapters.polymarket.book import (
    PolymarketBookError,
    PolymarketBookSyncState,
    parse_book,
)
from susqali.adapters.polymarket.discovery import PolymarketDiscoveryError, parse_market
from susqali.domain.values import Identifier

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/polymarket"
TOKEN = Identifier("yes-token-123")


def test_market_detail_resolves_explicit_binary_token_order() -> None:
    market = parse_market((FIXTURES / "market_detail.json").read_bytes())
    assert market.market_id == Identifier("market-123")
    assert market.condition_id == Identifier("condition-123")
    assert market.yes_token_id == TOKEN
    assert market.no_token_id == Identifier("no-token-123")


def test_market_detail_supports_labeled_tokens_and_rejects_conflicts() -> None:
    raw = json.dumps(
        {
            "id": "m",
            "conditionId": "c",
            "outcomes": {"yes": {"tokenId": "y"}, "no": {"token_id": "n"}},
        }
    )
    assert parse_market(raw).yes_token_id == Identifier("y")
    obj = json.loads((FIXTURES / "market_detail.json").read_text())
    obj["outcomes"] = {"yes": {"token_id": "other"}, "no": {"token_id": "no-token-123"}}
    with pytest.raises(PolymarketDiscoveryError, match="Conflicting"):
        parse_market(json.dumps(obj))


@pytest.mark.parametrize(
    "raw",
    [
        b'{"id":"m","id":"m","conditionId":"c","clobTokenIds":"[\\"y\\",\\"n\\"]"}',
        b'{"id":"m","conditionId":"c","clobTokenIds":"[1,2]"}',
        b'{"id":"m","conditionId":"c","clobTokenIds":"["same","same"]"}',
    ],
)
def test_market_detail_malformed_or_duplicate_tokens_fail_closed(raw: bytes) -> None:
    with pytest.raises(PolymarketDiscoveryError):
        parse_market(raw)


def test_rest_and_stream_books_parse_exact_values_and_best_quotes() -> None:
    raw = (FIXTURES / "book_snapshot.json").read_bytes()
    book = parse_book(raw, expected_token_id=TOKEN)
    event = parse_book((FIXTURES / "book_event.json").read_bytes(), expected_token_id=TOKEN)
    assert book.best_bid is not None and book.best_bid.price == Decimal("0.42")
    assert book.best_bid.size == Decimal("12.5")
    assert book.best_ask is not None and book.best_ask.price == Decimal("0.46")
    assert book.last_trade_price == Decimal("0.44")  # separate from executable quote
    assert event.minimum_order_size == Decimal("5")
    assert event.tick_size == Decimal("0.01")


@pytest.mark.parametrize(
    "change_token,expected_sync", [("yes-token-123", False), ("other-token", True)]
)
def test_price_change_invalidates_only_target_book_and_snapshot_recovers(
    change_token: str, expected_sync: bool
) -> None:
    state = PolymarketBookSyncState(TOKEN).accept_book(
        (FIXTURES / "book_snapshot.json").read_bytes()
    )
    raw = json.loads((FIXTURES / "price_change.json").read_text())
    raw["payload"]["priceChanges"][0]["tokenId"] = change_token
    updated = state.accept_price_change(json.dumps(raw))
    assert updated.synchronized is expected_sync
    recovered = updated.accept_book((FIXTURES / "book_event.json").read_bytes())
    assert recovered.synchronized


@pytest.mark.parametrize(
    "mutate",
    [
        lambda x: x.replace('"asset_id":"yes-token-123"', '"asset_id":"no-token-123"'),
        lambda x: x.replace('"price":"0.46"', '"price":"0.42"'),
        lambda x: x.replace('"size":"12.5"', '"size":"NaN"'),
        lambda x: x.replace('"timestamp":"1790712000000"', '"timestamp":1790712000000'),
    ],
)
def test_invalid_book_data_rejected(mutate: Callable[[str], str]) -> None:
    raw = (FIXTURES / "book_snapshot.json").read_text()
    with pytest.raises(PolymarketBookError):
        parse_book(mutate(raw), expected_token_id=TOKEN)


def test_sync_state_fails_closed_on_malformed_price_change() -> None:
    state = PolymarketBookSyncState(TOKEN).accept_book(
        (FIXTURES / "book_snapshot.json").read_bytes()
    )
    invalid = state.accept_price_change(b"not-json")
    assert not invalid.synchronized
