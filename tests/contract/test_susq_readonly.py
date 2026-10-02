import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.adapters.susq.readonly import (
    HttpFailureKind,
    SusqContractError,
    classify_http_status,
    parse_account_balance,
    parse_tournament_market_detail,
    parse_tournament_markets,
    parse_tournament_positions,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/susq"


def test_tournament_market_page_parses_explicit_ids_and_decimal_quotes() -> None:
    page = parse_tournament_markets((FIXTURES / "tournament_markets.json").read_bytes())
    assert page.total == 1 and page.limit == 20 and not page.has_more
    market = page.markets[0]
    assert market.market_id.value == "market-26"
    assert market.exchanges[0].exchange_id.value == "exchange-36"
    assert market.exchanges[0].latest_price == Decimal("0.61")
    assert market.exchanges[0].initial_price == Decimal("0.5")


def test_tournament_market_optional_creation_time_can_be_null() -> None:
    raw = json.loads((FIXTURES / "tournament_markets.json").read_text())
    raw["data"][0]["createdAt"] = None
    assert parse_tournament_markets(json.dumps(raw)).markets[0].market_id.value == "market-26"


@pytest.mark.parametrize("thumbnail", [None, "https://example.invalid/market.png"])
def test_current_catalog_display_metadata_is_validated_and_discarded(thumbnail: str | None) -> None:
    raw = json.loads((FIXTURES / "tournament_markets.json").read_text())
    raw["data"][0]["thumbnailUrl"] = thumbnail
    market = parse_tournament_markets(json.dumps(raw)).markets[0]
    assert market.market_id.value == "market-26"
    assert not hasattr(market, "thumbnail_url")


@pytest.mark.parametrize("thumbnail", [12, True, [], {}])
def test_current_catalog_rejects_invalid_display_metadata(thumbnail: object) -> None:
    raw = json.loads((FIXTURES / "tournament_markets.json").read_text())
    raw["data"][0]["thumbnailUrl"] = thumbnail
    with pytest.raises(SusqContractError):
        parse_tournament_markets(json.dumps(raw))


def test_tournament_market_detail_preserves_book_depth_and_checks_best_prices() -> None:
    detail = parse_tournament_market_detail(
        (FIXTURES / "tournament_market_detail.json").read_bytes()
    )
    book = detail.exchanges[0]
    assert book.best_bid == Decimal("0.42")
    assert book.best_ask == Decimal("0.46")
    assert book.bids[0].quantity == Decimal("12.5")
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    raw["exchanges"][0]["bestBid"] = 0.43
    with pytest.raises(SusqContractError, match="disagrees"):
        parse_tournament_market_detail(json.dumps(raw))


def test_tournament_market_detail_rejects_crossed_or_duplicate_levels() -> None:
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    raw["exchanges"][0]["asks"][0]["price"] = 0.42
    raw["exchanges"][0]["bestAsk"] = 0.42
    with pytest.raises(SusqContractError, match="Crossed"):
        parse_tournament_market_detail(json.dumps(raw))
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    raw["exchanges"][0]["bids"].append(raw["exchanges"][0]["bids"][0])
    with pytest.raises(SusqContractError, match="duplicate"):
        parse_tournament_market_detail(json.dumps(raw))


def test_tournament_market_detail_allows_empty_book_without_fabricating_prices() -> None:
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    exchange = raw["exchanges"][0]
    exchange.update(bids=[], asks=[], bestBid=None, bestAsk=None)
    parsed = parse_tournament_market_detail(json.dumps(raw))
    assert parsed.exchanges[0].best_bid is None
    assert parsed.exchanges[0].best_ask is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("bestAsk", "0.46"),
        ("hasArbitrageOpportunity", 0),
        ("overround", "1.02"),
    ],
)
def test_tournament_market_detail_rejects_wrong_schema_types(field: str, value: object) -> None:
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    raw[field] = value
    with pytest.raises(SusqContractError):
        parse_tournament_market_detail(json.dumps(raw))


def test_tournament_market_detail_rejects_duplicate_exchange_ids() -> None:
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    raw["exchanges"].append(raw["exchanges"][0])
    with pytest.raises(SusqContractError, match="Duplicate exchange"):
        parse_tournament_market_detail(json.dumps(raw))


def test_positions_preserve_fractional_quantities_as_decimal() -> None:
    result = parse_tournament_positions((FIXTURES / "tournament_positions.json").read_bytes())
    position = result.positions[0]
    assert position.quantity == Decimal("2.5")
    assert position.lots[0].quantity == Decimal("2.5")
    assert position.cost_basis == Decimal("1.0")
    assert result.total_unrealized_pnl == Decimal("0.5")


def test_account_parser_retains_only_balance_and_discards_profile_fields() -> None:
    account = parse_account_balance((FIXTURES / "account.json").read_bytes())
    assert account.balance == Decimal("100000")
    assert not hasattr(account, "email")
    raw = json.loads((FIXTURES / "account.json").read_text())
    raw["balance"] = None
    assert parse_account_balance(json.dumps(raw)).balance is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, HttpFailureKind.UNAUTHENTICATED),
        (403, HttpFailureKind.FORBIDDEN),
        (404, HttpFailureKind.NOT_FOUND),
        (409, HttpFailureKind.CONFLICT),
        (429, HttpFailureKind.RATE_LIMITED),
        (503, HttpFailureKind.UNAVAILABLE),
        (500, HttpFailureKind.SERVER_ERROR),
        (400, HttpFailureKind.CLIENT_ERROR),
        (302, HttpFailureKind.REDIRECT),
        (200, HttpFailureKind.UNEXPECTED),
        (True, HttpFailureKind.UNEXPECTED),
    ],
)
def test_http_failure_classification_is_status_only(status: int, expected: HttpFailureKind) -> None:
    assert classify_http_status(status) == expected


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.replace('"latestPrice":0.61', '"latestPrice":1.1'),
        lambda raw: raw.replace('"market-26"', '"bad id"'),
        lambda raw: raw.replace('"hasMore":false', '"hasMore":0'),
        lambda raw: raw.replace('"status":"open"', '"status":"trading"'),
        lambda raw: raw.replace('"initialPrice":0.5', '"initialPrice":0.5,"extra":true'),
    ],
)
def test_invalid_market_page_contract_fails_closed(mutate: Callable[[str], str]) -> None:
    raw = (FIXTURES / "tournament_markets.json").read_text()
    with pytest.raises(SusqContractError):
        parse_tournament_markets(mutate(raw))


def test_invalid_positions_contract_fails_closed() -> None:
    raw = json.loads((FIXTURES / "tournament_positions.json").read_text())
    raw["positions"][0]["currentPrice"] = 1.01
    with pytest.raises(SusqContractError, match="Probability"):
        parse_tournament_positions(json.dumps(raw))
    raw = json.loads((FIXTURES / "tournament_positions.json").read_text())
    raw["positions"][0]["lots"][0]["quantity"] = -1
    with pytest.raises(SusqContractError):
        parse_tournament_positions(json.dumps(raw))


def test_duplicate_fields_and_nonfinite_numbers_rejected() -> None:
    with pytest.raises(SusqContractError, match="Duplicate"):
        parse_tournament_markets(b'{"data":[],"data":[],"pagination":{}}')
    raw = (FIXTURES / "tournament_markets.json").read_bytes().replace(b"0.61", b"NaN")
    with pytest.raises(SusqContractError):
        parse_tournament_markets(raw)


def test_extreme_decimal_exponents_rejected() -> None:
    raw = (FIXTURES / "tournament_positions.json").read_text()
    raw = raw.replace('"unrealizedPnl":0.5', '"unrealizedPnl":1e999')
    with pytest.raises(SusqContractError):
        parse_tournament_positions(raw)


@pytest.mark.parametrize(
    "raw",
    [b"not-json", b"\xff", b"null", b" " * 5_000_001],
)
def test_response_loader_rejects_invalid_encoding_json_and_size(raw: bytes) -> None:
    with pytest.raises(SusqContractError):
        parse_tournament_markets(raw)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("username", 5),
        ("createdAt", None),
        ("id", "bad id"),
        ("balance", True),
        ("balance", -1),
        ("extra", "unsupported"),
    ],
)
def test_account_parser_rejects_invalid_identity_text_and_balance(
    field: str, value: object
) -> None:
    raw = json.loads((FIXTURES / "account.json").read_text())
    raw[field] = value
    with pytest.raises(SusqContractError):
        parse_account_balance(json.dumps(raw))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.update(data=None),
        lambda value: value.update(pagination={}),
        lambda value: value["pagination"].update(total=-1),
        lambda value: value["pagination"].update(limit=101),
        lambda value: value["pagination"].update(hasMore=1),
        lambda value: value["data"].append(value["data"][0]),
    ],
)
def test_market_page_rejects_invalid_collections_pagination_and_duplicates(
    mutate: Callable[[dict[str, object]], None],
) -> None:
    raw = json.loads((FIXTURES / "tournament_markets.json").read_text())
    mutate(raw)
    with pytest.raises(SusqContractError):
        parse_tournament_markets(json.dumps(raw))


@pytest.mark.parametrize(
    ("target", "field", "value"),
    [
        ("market", "categories", None),
        ("market", "exchanges", None),
        ("market", "creator", {"id": "x", "extra": 1}),
        ("market", "isComposite", 1),
        ("exchange", "option", 4),
        ("exchange", "extra", 1),
    ],
)
def test_nested_market_and_exchange_contracts_reject_malformed_fields(
    target: str, field: str, value: object
) -> None:
    raw = json.loads((FIXTURES / "tournament_markets.json").read_text())
    if target == "market":
        raw["data"][0][field] = value
    else:
        raw["data"][0]["exchanges"][0][field] = value
    with pytest.raises(SusqContractError):
        parse_tournament_markets(json.dumps(raw))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("categories", None),
        ("exchanges", None),
        ("creator", {"id": "x", "extra": 1}),
        ("hasArbitrageOpportunity", 1),
        ("status", "trading"),
    ],
)
def test_market_detail_rejects_bad_metadata_flags_and_collections(
    field: str, value: object
) -> None:
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    raw[field] = value
    with pytest.raises(SusqContractError):
        parse_tournament_market_detail(json.dumps(raw))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quantity", -1),
        ("price", 1.1),
        ("extra", 1),
    ],
)
def test_detail_book_levels_reject_invalid_quantity_price_and_fields(
    field: str, value: object
) -> None:
    raw = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    level = raw["exchanges"][0]["bids"][0]
    if field == "extra":
        level[field] = value
    else:
        level[field] = value
    with pytest.raises(SusqContractError):
        parse_tournament_market_detail(json.dumps(raw))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("settled", 1),
        ("lots", None),
        ("extra", "unsupported"),
    ],
)
def test_position_contract_rejects_invalid_flags_lots_and_extra_fields(
    field: str, value: object
) -> None:
    raw = json.loads((FIXTURES / "tournament_positions.json").read_text())
    position = raw["positions"][0]
    if field == "extra":
        position[field] = value
    else:
        position[field] = value
    with pytest.raises(SusqContractError):
        parse_tournament_positions(json.dumps(raw))


@pytest.mark.parametrize(
    ("field", "value"),
    [("quantity", -1), ("entryPrice", 1.2), ("extra", 1)],
)
def test_position_lot_contract_rejects_invalid_numeric_fields(field: str, value: object) -> None:
    raw = json.loads((FIXTURES / "tournament_positions.json").read_text())
    raw["positions"][0]["lots"][0][field] = value
    with pytest.raises(SusqContractError):
        parse_tournament_positions(json.dumps(raw))


def test_detail_exchange_and_positions_summary_schema_are_strict() -> None:
    detail = json.loads((FIXTURES / "tournament_market_detail.json").read_text())
    detail["exchanges"][0]["extra"] = True
    with pytest.raises(SusqContractError, match="exchange fields"):
        parse_tournament_market_detail(json.dumps(detail))
    positions = json.loads((FIXTURES / "tournament_positions.json").read_text())
    positions["summary"]["extra"] = 0
    with pytest.raises(SusqContractError, match="summary fields"):
        parse_tournament_positions(json.dumps(positions))
