"""Strict, deterministic parser and state fold for Kalshi orderbook messages.

This module has no networking, credentials, wall-clock reads, logging, or order
capability. Venue size remains Decimal because the canonical foundation supports
whole shares only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from susqali.domain.values import DomainError, Identifier, Price

MAX_MESSAGE_BYTES = 64_000
MAX_LEVELS = 10_000
MAX_VENUE_SIZE = Decimal("999999999999999999.999999")
_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,6})?\Z")
_SIGNED_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,6})?\Z")


class KalshiBookError(ValueError):
    """Malformed, stale, or inconsistent book message; raw input is not echoed."""


@dataclass(frozen=True, slots=True)
class PriceLevel:
    price: Price
    size: Decimal


@dataclass(frozen=True, slots=True)
class BestQuote:
    yes_bid: Price | None
    yes_bid_size: Decimal
    yes_ask: Price | None
    yes_ask_size: Decimal


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise KalshiBookError("Duplicate JSON field")
        result[key] = value
    return result


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise KalshiBookError("Expected JSON object")
    return value


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise KalshiBookError("Expected string field")
    return value


def _integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise KalshiBookError("Expected nonnegative integer field")
    return value


def _decimal(value: object, *, signed: bool = False) -> Decimal:
    text = _string(value)
    pattern = _SIGNED_DECIMAL if signed else _DECIMAL
    if not pattern.fullmatch(text):
        raise KalshiBookError("Invalid fixed-point decimal")
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        raise KalshiBookError("Invalid fixed-point decimal") from None
    if not parsed.is_finite():
        raise KalshiBookError("Invalid fixed-point decimal")
    return parsed


def _price(value: object) -> Price:
    try:
        return Price.from_string(_string(value))
    except DomainError:
        raise KalshiBookError("Invalid binary price") from None


def _timestamp(value: object, timestamp_ms: object) -> datetime:
    text = _string(value)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise KalshiBookError("Invalid event timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise KalshiBookError("Timestamp must include a timezone")
    if type(timestamp_ms) is not int or timestamp_ms < 0:
        raise KalshiBookError("Invalid millisecond timestamp")
    parsed_utc = parsed.astimezone(UTC)
    elapsed = parsed_utc - datetime(1970, 1, 1, tzinfo=UTC)
    epoch_ms = (elapsed.days * 86_400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000
    if epoch_ms != timestamp_ms:
        raise KalshiBookError("Inconsistent event timestamps")
    return parsed_utc


def _load(raw: str | bytes) -> dict[str, object]:
    try:
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        if not isinstance(encoded, bytes) or len(encoded) > MAX_MESSAGE_BYTES:
            raise KalshiBookError("Message exceeds size limit")
        decoded = encoded.decode("utf-8")
        value = json.loads(decoded, object_pairs_hook=_unique_object)
    except KalshiBookError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise KalshiBookError("Invalid JSON message") from None
    return _object(value)


def _envelope(raw: str | bytes, expected_type: str) -> tuple[int, int, dict[str, object]]:
    envelope = _load(raw)
    if set(envelope) != {"type", "sid", "seq", "msg"}:
        raise KalshiBookError("Unsupported envelope fields")
    if envelope["type"] != expected_type:
        raise KalshiBookError("Unexpected message type")
    return _integer(envelope["sid"]), _integer(envelope["seq"]), _object(envelope["msg"])


def _levels(value: object) -> tuple[PriceLevel, ...]:
    if not isinstance(value, list) or len(value) > MAX_LEVELS:
        raise KalshiBookError("Invalid or oversized orderbook side")
    parsed: dict[int, PriceLevel] = {}
    for row in value:
        if not isinstance(row, list) or len(row) != 2:
            raise KalshiBookError("Invalid orderbook level")
        price = _price(row[0])
        size = _decimal(row[1])
        if size <= 0 or size > MAX_VENUE_SIZE or price.ticks in parsed:
            raise KalshiBookError("Invalid or duplicate orderbook level")
        parsed[price.ticks] = PriceLevel(price, size)
    return tuple(parsed[tick] for tick in sorted(parsed))


@dataclass(frozen=True, slots=True)
class KalshiOrderBook:
    """Validated binary YES/NO bid book with contiguous delta application."""

    subscription_id: int
    sequence: int
    market_ticker: Identifier
    market_id: Identifier
    yes_bids: tuple[PriceLevel, ...]
    no_bids: tuple[PriceLevel, ...]
    event_timestamp: datetime | None = None

    @classmethod
    def from_snapshot(cls, raw: str | bytes) -> KalshiOrderBook:
        sid, sequence, message = _envelope(raw, "orderbook_snapshot")
        if set(message) != {"market_ticker", "market_id", "yes_dollars_fp", "no_dollars_fp"}:
            raise KalshiBookError("Unsupported snapshot fields")
        try:
            ticker = Identifier(_string(message["market_ticker"]))
            market_id = Identifier(_string(message["market_id"]))
        except DomainError:
            raise KalshiBookError("Invalid market identifier") from None
        book = cls(
            sid,
            sequence,
            ticker,
            market_id,
            _levels(message["yes_dollars_fp"]),
            _levels(message["no_dollars_fp"]),
        )
        book._assert_not_crossed()
        return book

    def apply_delta(self, raw: str | bytes) -> KalshiOrderBook:
        """Return a new book; on any fault, leave this snapshot untouched."""
        sid, sequence, message = _envelope(raw, "orderbook_delta")
        if set(message) != {
            "market_ticker",
            "market_id",
            "price_dollars",
            "delta_fp",
            "side",
            "ts",
            "ts_ms",
        }:
            raise KalshiBookError("Unsupported delta fields")
        if sid != self.subscription_id or sequence != self.sequence + 1:
            raise KalshiBookError("Subscription mismatch or sequence gap")
        if (
            message["market_ticker"] != self.market_ticker.value
            or message["market_id"] != self.market_id.value
        ):
            raise KalshiBookError("Market mismatch")
        side = _string(message["side"])
        if side not in {"yes", "no"}:
            raise KalshiBookError("Invalid book side")
        price = _price(message["price_dollars"])
        change = _decimal(message["delta_fp"], signed=True)
        event_timestamp = _timestamp(message["ts"], message["ts_ms"])
        old_levels = self.yes_bids if side == "yes" else self.no_bids
        levels = {level.price.ticks: level.size for level in old_levels}
        total = levels.get(price.ticks, Decimal(0)) + change
        if total < 0:
            raise KalshiBookError("Delta would create negative depth")
        if total > MAX_VENUE_SIZE:
            raise KalshiBookError("Delta exceeds the supported size bound")
        if total == 0:
            levels.pop(price.ticks, None)
        else:
            levels[price.ticks] = total
        updated = tuple(PriceLevel(Price(ticks), levels[ticks]) for ticks in sorted(levels))
        updated_book = KalshiOrderBook(
            self.subscription_id,
            sequence,
            self.market_ticker,
            self.market_id,
            updated if side == "yes" else self.yes_bids,
            updated if side == "no" else self.no_bids,
            event_timestamp,
        )
        updated_book._assert_not_crossed()
        return updated_book

    def _assert_not_crossed(self) -> None:
        quote = self.best_quote()
        if (
            quote.yes_bid is not None
            and quote.yes_ask is not None
            and quote.yes_bid > quote.yes_ask
        ):
            raise KalshiBookError("Crossed orderbook")

    def best_quote(self) -> BestQuote:
        best_yes_bid = max(self.yes_bids, key=lambda level: level.price.ticks, default=None)
        best_no_bid = max(self.no_bids, key=lambda level: level.price.ticks, default=None)
        return BestQuote(
            best_yes_bid.price if best_yes_bid else None,
            best_yes_bid.size if best_yes_bid else Decimal(0),
            best_no_bid.price.complement() if best_no_bid else None,
            best_no_bid.size if best_no_bid else Decimal(0),
        )
