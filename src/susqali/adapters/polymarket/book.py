"""Offline Polymarket public CLOB book contracts; deliberately no transport."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from susqali.domain.values import DomainError, Identifier

MAX_MESSAGE_BYTES = 1_000_000
MAX_LEVELS = 10_000
_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,18})?\Z")
_MILLIS = re.compile(r"[0-9]{1,16}\Z")


class PolymarketBookError(ValueError):
    """Malformed or inconsistent public book message."""


@dataclass(frozen=True, slots=True)
class PriceLevel:
    price: Decimal
    size: Decimal


@dataclass(frozen=True, slots=True)
class PolymarketBook:
    market_id: Identifier
    token_id: Identifier
    timestamp: datetime
    bids: tuple[PriceLevel, ...]
    asks: tuple[PriceLevel, ...]
    book_hash: str | None
    minimum_order_size: Decimal | None
    tick_size: Decimal | None
    negative_risk: bool | None
    last_trade_price: Decimal | None

    @property
    def best_bid(self) -> PriceLevel | None:
        return max(self.bids, key=lambda level: level.price, default=None)

    @property
    def best_ask(self) -> PriceLevel | None:
        return min(self.asks, key=lambda level: level.price, default=None)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PolymarketBookError("Duplicate JSON field")
        result[key] = value
    return result


def _obj(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise PolymarketBookError("Expected object")
    return value


def _id(value: object) -> Identifier:
    if not isinstance(value, str):
        raise PolymarketBookError("Expected identifier")
    try:
        return Identifier(value)
    except DomainError:
        raise PolymarketBookError("Invalid identifier") from None


def _decimal(value: object, *, probability: bool = False, positive: bool = False) -> Decimal:
    if not isinstance(value, str) or not _DECIMAL.fullmatch(value):
        raise PolymarketBookError("Invalid fixed-point decimal")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise PolymarketBookError("Invalid fixed-point decimal") from None
    if probability and not Decimal(0) <= result <= Decimal(1):
        raise PolymarketBookError("Price outside binary range")
    if positive and result <= 0:
        raise PolymarketBookError("Expected positive decimal")
    return result


def _time(value: object) -> datetime:
    if isinstance(value, str) and _MILLIS.fullmatch(value):
        millis = int(value)
        if millis > 253_402_300_799_999:
            raise PolymarketBookError("Timestamp out of range")
        try:
            return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=millis)
        except (OverflowError, ValueError):
            raise PolymarketBookError("Invalid timestamp") from None
    raise PolymarketBookError("Expected millisecond timestamp string")


def _levels(value: object) -> tuple[PriceLevel, ...]:
    if not isinstance(value, list) or len(value) > MAX_LEVELS:
        raise PolymarketBookError("Invalid or oversized side")
    seen: set[Decimal] = set()
    result: list[PriceLevel] = []
    for raw_level in value:
        level = _obj(raw_level)
        if set(level) != {"price", "size"}:
            raise PolymarketBookError("Unsupported level fields")
        price = _decimal(level["price"], probability=True)
        size = _decimal(level["size"], positive=True)
        if price in seen:
            raise PolymarketBookError("Duplicate price level")
        seen.add(price)
        result.append(PriceLevel(price, size))
    return tuple(result)


def parse_book(raw: str | bytes, *, expected_token_id: Identifier) -> PolymarketBook:
    """Parse raw CLOB REST book or a current market-channel `book` event."""
    try:
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        if not isinstance(encoded, bytes) or len(encoded) > MAX_MESSAGE_BYTES:
            raise PolymarketBookError("Message exceeds size limit")
        root = _obj(json.loads(encoded.decode("utf-8"), object_pairs_hook=_unique))
    except PolymarketBookError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise PolymarketBookError("Invalid JSON book") from None
    if root.get("type") == "book" and "payload" in root:
        if set(root) != {"topic", "type", "payload"}:
            raise PolymarketBookError("Unsupported stream envelope fields")
        if root.get("topic") != "market":
            raise PolymarketBookError("Unexpected stream topic")
        data = _obj(root["payload"])
        names = {
            "market": "market",
            "asset_id": "tokenId",
            "timestamp": "timestamp",
            "hash": "hash",
            "bids": "bids",
            "asks": "asks",
            "min_order_size": "minOrderSize",
            "tick_size": "tickSize",
            "neg_risk": "negRisk",
            "last_trade_price": "lastTradePrice",
        }
    else:
        data = root
        if "event_type" in data:
            if data["event_type"] != "book":
                raise PolymarketBookError("Unexpected raw stream event")
            data = {key: value for key, value in data.items() if key != "event_type"}
        names = {
            "market": "market",
            "asset_id": "asset_id",
            "timestamp": "timestamp",
            "hash": "hash",
            "bids": "bids",
            "asks": "asks",
            "min_order_size": "min_order_size",
            "tick_size": "tick_size",
            "neg_risk": "neg_risk",
            "last_trade_price": "last_trade_price",
        }
    allowed = set(names.values())
    if not data.keys() <= allowed:
        raise PolymarketBookError("Unsupported book fields")
    required = {names[key] for key in ("market", "asset_id", "timestamp", "bids", "asks")}
    if not required <= data.keys():
        raise PolymarketBookError("Book missing required fields")
    token_id = _id(data["asset_id"] if names["asset_id"] == "asset_id" else data["tokenId"])
    if token_id != expected_token_id:
        raise PolymarketBookError("Unexpected token ID")
    optional: dict[str, object] = {}
    for name in ("hash", "min_order_size", "tick_size", "neg_risk", "last_trade_price"):
        key = names[name]
        optional[name] = data.get(key)
    hash_value = optional["hash"]
    if hash_value is not None and (not isinstance(hash_value, str) or len(hash_value) > 256):
        raise PolymarketBookError("Invalid book hash")
    neg_risk = optional["neg_risk"]
    if neg_risk is not None and type(neg_risk) is not bool:
        raise PolymarketBookError("Invalid negative-risk flag")
    minimum = (
        None
        if optional["min_order_size"] is None
        else _decimal(optional["min_order_size"], positive=True)
    )
    tick = None if optional["tick_size"] is None else _decimal(optional["tick_size"], positive=True)
    if tick is not None and tick > 1:
        raise PolymarketBookError("Invalid tick size")
    last = (
        None
        if optional["last_trade_price"] is None
        else _decimal(optional["last_trade_price"], probability=True)
    )
    bids, asks = _levels(data["bids"]), _levels(data["asks"])
    best_bid = max((level.price for level in bids), default=None)
    best_ask = min((level.price for level in asks), default=None)
    if best_bid is not None and best_ask is not None and best_bid >= best_ask:
        raise PolymarketBookError("Crossed or locked orderbook")
    try:
        market_id = _id(data["market"])
    except KeyError:
        raise PolymarketBookError("Book missing market identity") from None
    return PolymarketBook(
        market_id,
        token_id,
        _time(data["timestamp"]),
        bids,
        asks,
        hash_value,
        minimum,
        tick,
        neg_risk,
        last,
    )


@dataclass(frozen=True, slots=True)
class PolymarketBookSyncState:
    """Price changes invalidate; undocumented size semantics are never guessed."""

    token_id: Identifier
    book: PolymarketBook | None = None

    @property
    def synchronized(self) -> bool:
        return self.book is not None

    def accept_book(self, raw: str | bytes) -> PolymarketBookSyncState:
        try:
            book = parse_book(raw, expected_token_id=self.token_id)
        except PolymarketBookError:
            return PolymarketBookSyncState(self.token_id)
        return PolymarketBookSyncState(self.token_id, book)

    def accept_price_change(self, raw: str | bytes) -> PolymarketBookSyncState:
        try:
            encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
            if not isinstance(encoded, bytes) or len(encoded) > MAX_MESSAGE_BYTES:
                raise PolymarketBookError("Message exceeds size limit")
            root = _obj(json.loads(encoded.decode("utf-8"), object_pairs_hook=_unique))
            if root.get("topic") != "market" or root.get("type") != "price_change":
                raise PolymarketBookError("Unexpected event")
            payload = _obj(root.get("payload"))
            changes = payload.get("priceChanges")
            if not isinstance(changes, list):
                raise PolymarketBookError("Missing price changes")
            affects_token = False
            for raw_change in changes:
                change = _obj(raw_change)
                if "tokenId" not in change:
                    raise PolymarketBookError("Missing changed token")
                if _id(change["tokenId"]) == self.token_id:
                    affects_token = True
            return PolymarketBookSyncState(self.token_id, None if affects_token else self.book)
        except (PolymarketBookError, UnicodeError, json.JSONDecodeError, TypeError):
            return PolymarketBookSyncState(self.token_id)
