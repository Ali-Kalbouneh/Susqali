"""Bounded parsers for documented Susquehanna read-only API responses."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from susqali.domain.values import DomainError, Identifier, utc

MAX_RESPONSE_BYTES = 5_000_000
MAX_ROWS = 10_000
MAX_TEXT = 20_000
_DECIMAL_TEXT = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,18})?\Z")


class SusqContractError(ValueError):
    """Malformed read-only API response; response contents are never echoed."""


class HttpFailureKind(StrEnum):
    UNAUTHENTICATED = "unauthenticated"
    FORBIDDEN = "forbidden_or_wrong_scope"
    NOT_FOUND = "not_found_or_wrong_scope"
    CONFLICT = "conflict_or_incomplete_valuation"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "temporarily_unavailable"
    SERVER_ERROR = "server_error"
    CLIENT_ERROR = "client_error"
    REDIRECT = "unexpected_redirect"
    UNEXPECTED = "unexpected_status"


def classify_http_status(status: int) -> HttpFailureKind:
    """Classify HTTP status without inspecting/logging bodies or auth headers."""
    if type(status) is not int or not 100 <= status <= 599:
        return HttpFailureKind.UNEXPECTED
    return {
        301: HttpFailureKind.REDIRECT,
        302: HttpFailureKind.REDIRECT,
        303: HttpFailureKind.REDIRECT,
        307: HttpFailureKind.REDIRECT,
        308: HttpFailureKind.REDIRECT,
        401: HttpFailureKind.UNAUTHENTICATED,
        403: HttpFailureKind.FORBIDDEN,
        404: HttpFailureKind.NOT_FOUND,
        409: HttpFailureKind.CONFLICT,
        429: HttpFailureKind.RATE_LIMITED,
        503: HttpFailureKind.UNAVAILABLE,
    }.get(
        status,
        HttpFailureKind.SERVER_ERROR
        if status >= 500
        else (HttpFailureKind.CLIENT_ERROR if status >= 400 else HttpFailureKind.UNEXPECTED),
    )


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SusqContractError("Duplicate JSON field")
        result[key] = value
    return result


def _bad_constant(_: str) -> object:
    raise SusqContractError("Non-finite JSON number")


def _load(raw: str | bytes) -> object:
    try:
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        if not isinstance(encoded, bytes) or len(encoded) > MAX_RESPONSE_BYTES:
            raise SusqContractError("Response exceeds size limit")
        return json.loads(
            encoded.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_float=Decimal,
            parse_constant=_bad_constant,
        )
    except SusqContractError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        raise SusqContractError("Invalid API response JSON") from None


def _obj(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise SusqContractError("Expected response object")
    return value


def _text(value: object, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        raise SusqContractError("Invalid response text")
    return value


def _required_text(value: object) -> str:
    result = _text(value)
    if result is None:
        raise SusqContractError("Missing required text")
    return result


def _identifier(value: object) -> Identifier:
    try:
        return Identifier(_required_text(value))
    except (DomainError, SusqContractError):
        raise SusqContractError("Invalid response identifier") from None


def _decimal(value: object, *, probability: bool = False, nonnegative: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise SusqContractError("Invalid numeric response value")
    if isinstance(value, int):
        text = str(value)
        if not _DECIMAL_TEXT.fullmatch(text):
            raise SusqContractError("Numeric response exceeds supported bounds")
        result = Decimal(value)
    elif isinstance(value, Decimal):
        exponent = value.as_tuple().exponent
        if (
            not value.is_finite()
            or len(value.as_tuple().digits) > 36
            or value.adjusted() < -18
            or value.adjusted() > 18
            or not isinstance(exponent, int)
            or exponent < -18
            or exponent > 18
        ):
            raise SusqContractError("Invalid numeric response value")
        result = value
    else:
        raise SusqContractError("Expected JSON number")
    if probability and not Decimal(0) <= result <= Decimal(1):
        raise SusqContractError("Probability outside [0, 1]")
    if nonnegative and result < 0:
        raise SusqContractError("Expected nonnegative response value")
    return result


def _optional_decimal(value: object, **kwargs: bool) -> Decimal | None:
    return None if value is None else _decimal(value, **kwargs)


@dataclass(frozen=True, slots=True)
class TournamentExchange:
    exchange_id: Identifier
    option: str | None
    latest_price: Decimal | None
    initial_price: Decimal | None


@dataclass(frozen=True, slots=True)
class TournamentMarket:
    market_id: Identifier
    title: str
    status: str
    categories: tuple[str, ...]
    is_composite: bool
    is_multi_outcome: bool
    exchanges: tuple[TournamentExchange, ...]


@dataclass(frozen=True, slots=True)
class TournamentMarketsPage:
    markets: tuple[TournamentMarket, ...]
    total: int
    limit: int
    has_more: bool
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class TournamentBookLevel:
    price: Decimal
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class BookVersion:
    sequence: int
    at: datetime


def _book_version(value: object) -> BookVersion | None:
    if value is None:
        return None
    raw = _obj(value)
    if set(raw) != {"sequence", "at"}:
        raise SusqContractError("Unsupported book version fields")
    sequence = raw["sequence"]
    if type(sequence) is not int or not 0 <= sequence <= 2**63 - 1:
        raise SusqContractError("Invalid book version sequence")
    try:
        at = utc(datetime.fromisoformat(_required_text(raw["at"]).replace("Z", "+00:00")))
    except (ValueError, DomainError):
        raise SusqContractError("Invalid book version timestamp") from None
    return BookVersion(sequence, at)


@dataclass(frozen=True, slots=True)
class TournamentBookExchange:
    exchange_id: Identifier
    option: str | None
    latest_price: Decimal | None
    initial_price: Decimal | None
    bids: tuple[TournamentBookLevel, ...]
    asks: tuple[TournamentBookLevel, ...]
    best_bid: Decimal | None
    best_ask: Decimal | None
    as_of: BookVersion | None = None


@dataclass(frozen=True, slots=True)
class TournamentMarketDetail:
    market_id: Identifier
    title: str
    status: str
    is_composite: bool
    is_multi_outcome: bool
    exchanges: tuple[TournamentBookExchange, ...]


@dataclass(frozen=True, slots=True)
class PositionLot:
    lot_id: Identifier
    side: str
    quantity: Decimal
    entry_price: Decimal
    opened_at: str


@dataclass(frozen=True, slots=True)
class TournamentPosition:
    exchange_id: Identifier
    market_id: Identifier
    market_title: str
    option: str | None
    settled: bool
    quantity: Decimal
    average_cost: Decimal
    current_price: Decimal | None
    market_value: Decimal
    cost_basis: Decimal
    unrealized_pnl: Decimal
    unrealized_pnl_percent: Decimal
    money_earned: Decimal
    lots: tuple[PositionLot, ...]


@dataclass(frozen=True, slots=True)
class TournamentPositions:
    positions: tuple[TournamentPosition, ...]
    total_cost_basis: Decimal
    total_market_value: Decimal
    total_unrealized_pnl: Decimal


@dataclass(frozen=True, slots=True)
class AccountBalance:
    """Minimal account response projection; profile/PII fields are discarded."""

    balance: Decimal | None


def parse_account_balance(raw: str | bytes) -> AccountBalance:
    """Validate `GET /account` but retain only its competition/global balance."""
    root = _obj(_load(raw))
    expected = {"id", "username", "email", "createdAt", "avatarUrl", "bio", "balance"}
    if set(root) != expected:
        raise SusqContractError("Unsupported account response fields")
    _identifier(root["id"])
    _text(root["username"], nullable=True)
    _text(root["email"], nullable=True)
    _required_text(root["createdAt"])
    _text(root["avatarUrl"], nullable=True)
    _text(root["bio"], nullable=True)
    return AccountBalance(_optional_decimal(root["balance"], nonnegative=True))


def _exchange(value: object) -> TournamentExchange:
    raw = _obj(value)
    expected = {"id", "option", "latestPrice", "initialPrice"}
    if set(raw) != expected:
        raise SusqContractError("Unsupported tournament exchange fields")
    return TournamentExchange(
        _identifier(raw["id"]),
        _text(raw["option"], nullable=True),
        _optional_decimal(raw["latestPrice"], probability=True),
        _optional_decimal(raw["initialPrice"], probability=True),
    )


def _market(value: object) -> TournamentMarket:
    raw = _obj(value)
    expected = {
        "id",
        "title",
        "status",
        "createdAt",
        "settlementDate",
        "settledWith",
        "settledOn",
        "categories",
        "isComposite",
        "isMultiOutcome",
        "exchanges",
        "creator",
    }
    # Preserve replay of the earlier documented schema, while supporting the
    # current optional display metadata without retaining or fetching its URL.
    if set(raw) not in (expected, expected | {"thumbnailUrl"}):
        raise SusqContractError("Unsupported tournament market fields")
    if "thumbnailUrl" in raw:
        _text(raw["thumbnailUrl"], nullable=True)
    if raw["status"] not in {"open", "closed", "settled"}:
        raise SusqContractError("Invalid market status")
    categories = raw["categories"]
    exchanges = raw["exchanges"]
    creator = raw["creator"]
    if (
        not isinstance(categories, list)
        or len(categories) > 100
        or not isinstance(exchanges, list)
        or len(exchanges) > 1_000
    ):
        raise SusqContractError("Invalid market collections")
    if creator is not None:
        creator_obj = _obj(creator)
        if set(creator_obj) != {"id", "username"}:
            raise SusqContractError("Unsupported creator fields")
        _identifier(creator_obj["id"])
        _text(creator_obj["username"], nullable=True)
    for field in ("createdAt", "settlementDate", "settledWith", "settledOn"):
        _text(raw[field], nullable=True)
    if type(raw["isComposite"]) is not bool or type(raw["isMultiOutcome"]) is not bool:
        raise SusqContractError("Invalid market flags")
    return TournamentMarket(
        _identifier(raw["id"]),
        _required_text(raw["title"]),
        raw["status"],
        tuple(_required_text(item) for item in categories),
        raw["isComposite"],
        raw["isMultiOutcome"],
        tuple(_exchange(item) for item in exchanges),
    )


def parse_tournament_markets(raw: str | bytes) -> TournamentMarketsPage:
    """Parse `GET /tournaments/{slug}/markets`; never infer mapping equivalence."""
    root = _obj(_load(raw))
    if set(root) != {"data", "pagination"}:
        raise SusqContractError("Unsupported markets response fields")
    rows = root["data"]
    pagination = _obj(root["pagination"])
    if not isinstance(rows, list) or len(rows) > 100:
        raise SusqContractError("Invalid or oversized market page")
    if set(pagination) != {"total", "limit", "hasMore", "nextCursor"}:
        raise SusqContractError("Unsupported pagination fields")
    total, limit, more = pagination["total"], pagination["limit"], pagination["hasMore"]
    if type(total) is not int or total < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise SusqContractError("Invalid pagination values")
    if type(more) is not bool:
        raise SusqContractError("Invalid pagination flag")
    cursor = _text(pagination["nextCursor"], nullable=True)
    markets = tuple(_market(item) for item in rows)
    if len({item.market_id for item in markets}) != len(markets):
        raise SusqContractError("Duplicate market ID")
    return TournamentMarketsPage(markets, total, limit, more, cursor)


def _book_levels(value: object) -> tuple[TournamentBookLevel, ...]:
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise SusqContractError("Invalid or oversized orderbook side")
    levels: list[TournamentBookLevel] = []
    seen: set[Decimal] = set()
    for item in value:
        level = _obj(item)
        if set(level) != {"price", "quantity"}:
            raise SusqContractError("Unsupported orderbook level fields")
        price = _decimal(level["price"], probability=True)
        quantity = _decimal(level["quantity"], nonnegative=True)
        if quantity == 0 or price in seen:
            raise SusqContractError("Invalid or duplicate orderbook level")
        seen.add(price)
        levels.append(TournamentBookLevel(price, quantity))
    return tuple(levels)


def _book_exchange(value: object) -> TournamentBookExchange:
    raw = _obj(value)
    expected = {"id", "option", "latestPrice", "initialPrice", "bids", "asks", "bestBid", "bestAsk"}
    if set(raw) not in (expected, expected | {"asOf"}):
        raise SusqContractError("Unsupported orderbook exchange fields")
    bids, asks = _book_levels(raw["bids"]), _book_levels(raw["asks"])
    best_bid = _optional_decimal(raw["bestBid"], probability=True)
    best_ask = _optional_decimal(raw["bestAsk"], probability=True)
    computed_bid = max((level.price for level in bids), default=None)
    computed_ask = min((level.price for level in asks), default=None)
    if best_bid != computed_bid or best_ask != computed_ask:
        raise SusqContractError("Reported best price disagrees with orderbook levels")
    if best_bid is not None and best_ask is not None and best_bid >= best_ask:
        raise SusqContractError("Crossed or locked tournament orderbook")
    return TournamentBookExchange(
        _identifier(raw["id"]),
        _text(raw["option"], nullable=True),
        _optional_decimal(raw["latestPrice"], probability=True),
        _optional_decimal(raw["initialPrice"], probability=True),
        bids,
        asks,
        best_bid,
        best_ask,
        _book_version(raw.get("asOf")),
    )


def parse_tournament_market_detail(raw: str | bytes) -> TournamentMarketDetail:
    """Parse scoped market detail with embedded exchange orderbooks.

    Current engine reads carry BookVersion; legacy/database reads remain unversioned.
    """
    market = _obj(_load(raw))
    expected = {
        "id",
        "title",
        "status",
        "createdAt",
        "settlementDate",
        "settledWith",
        "settledOn",
        "categories",
        "isComposite",
        "isMultiOutcome",
        "exchanges",
        "creator",
        "overround",
        "hasArbitrageOpportunity",
    }
    if set(market) not in (expected, expected | {"thumbnailUrl"}):
        raise SusqContractError("Unsupported tournament market detail fields")
    if "thumbnailUrl" in market:
        _text(market["thumbnailUrl"], nullable=True)
    if market["status"] not in {"open", "closed", "settled"}:
        raise SusqContractError("Invalid market status")
    for field in ("createdAt", "settlementDate", "settledWith", "settledOn"):
        _text(market[field], nullable=True)
    categories = market["categories"]
    exchanges = market["exchanges"]
    if (
        not isinstance(categories, list)
        or len(categories) > 100
        or not isinstance(exchanges, list)
        or len(exchanges) > 1_000
    ):
        raise SusqContractError("Invalid market detail collections")
    for category in categories:
        _required_text(category)
    creator = market["creator"]
    if creator is not None:
        creator_obj = _obj(creator)
        if set(creator_obj) != {"id", "username"}:
            raise SusqContractError("Unsupported creator fields")
        _identifier(creator_obj["id"])
        _text(creator_obj["username"], nullable=True)
    if (
        type(market["isComposite"]) is not bool
        or type(market["isMultiOutcome"]) is not bool
        or type(market["hasArbitrageOpportunity"]) is not bool
    ):
        raise SusqContractError("Invalid market detail flags")
    _optional_decimal(market["overround"], nonnegative=True)
    parsed_exchanges = tuple(_book_exchange(item) for item in exchanges)
    if len({item.exchange_id for item in parsed_exchanges}) != len(parsed_exchanges):
        raise SusqContractError("Duplicate exchange ID")
    return TournamentMarketDetail(
        _identifier(market["id"]),
        _required_text(market["title"]),
        market["status"],
        market["isComposite"],
        market["isMultiOutcome"],
        parsed_exchanges,
    )


def _lot(value: object) -> PositionLot:
    raw = _obj(value)
    if set(raw) != {"lotId", "side", "quantity", "entryPrice", "openedAt"}:
        raise SusqContractError("Unsupported position lot fields")
    return PositionLot(
        _identifier(raw["lotId"]),
        _text(raw["side"]),  # type: ignore[arg-type]
        _decimal(raw["quantity"], nonnegative=True),
        _decimal(raw["entryPrice"], probability=True),
        _text(raw["openedAt"]),  # type: ignore[arg-type]
    )


def _position(value: object) -> TournamentPosition:
    raw = _obj(value)
    expected = {
        "exchangeId",
        "marketId",
        "marketTitle",
        "option",
        "settled",
        "quantity",
        "avgCost",
        "currentPrice",
        "marketValue",
        "costBasis",
        "unrealizedPnl",
        "unrealizedPnlPct",
        "moneyEarned",
        "lots",
    }
    if set(raw) != expected:
        raise SusqContractError("Unsupported position fields")
    lots = raw["lots"]
    if not isinstance(lots, list) or len(lots) > MAX_ROWS:
        raise SusqContractError("Invalid or oversized position lots")
    if type(raw["settled"]) is not bool:
        raise SusqContractError("Invalid settled flag")
    return TournamentPosition(
        _identifier(raw["exchangeId"]),
        _identifier(raw["marketId"]),
        _required_text(raw["marketTitle"]),
        _text(raw["option"], nullable=True),
        raw["settled"],
        _decimal(raw["quantity"]),
        _decimal(raw["avgCost"], probability=True),
        _optional_decimal(raw["currentPrice"], probability=True),
        _decimal(raw["marketValue"]),
        _decimal(raw["costBasis"], nonnegative=True),
        _decimal(raw["unrealizedPnl"]),
        _decimal(raw["unrealizedPnlPct"]),
        _decimal(raw["moneyEarned"]),
        tuple(_lot(item) for item in lots),
    )


def parse_tournament_positions(raw: str | bytes) -> TournamentPositions:
    """Parse tournament-scoped FIFO positions; keep all numeric values Decimal."""
    root = _obj(_load(raw))
    if set(root) != {"positions", "summary"}:
        raise SusqContractError("Unsupported positions response fields")
    rows = root["positions"]
    summary = _obj(root["summary"])
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise SusqContractError("Invalid or oversized positions")
    if set(summary) != {"totalMarketValue", "totalCostBasis", "totalUnrealizedPnl"}:
        raise SusqContractError("Unsupported positions summary fields")
    positions = tuple(_position(item) for item in rows)
    return TournamentPositions(
        positions,
        _decimal(summary["totalCostBasis"], nonnegative=True),
        _decimal(summary["totalMarketValue"]),
        _decimal(summary["totalUnrealizedPnl"]),
    )
