"""Bounded parser for public Kalshi event discovery responses; no HTTP client."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from susqali.domain.values import DomainError, Identifier

MAX_RESPONSE_BYTES = 5_000_000
MAX_EVENTS = 200
MAX_MARKETS_PER_EVENT = 500
MAX_TEXT_LENGTH = 20_000


class KalshiDiscoveryError(ValueError):
    """Invalid discovery response; error messages omit upstream payload values."""


@dataclass(frozen=True, slots=True)
class MarketMetadata:
    ticker: Identifier
    event_ticker: Identifier
    market_type: str
    title: str
    subtitle: str
    yes_subtitle: str
    no_subtitle: str
    status: str
    rules_primary: str
    rules_secondary: str
    updated_time: datetime


@dataclass(frozen=True, slots=True)
class EventMetadata:
    ticker: Identifier
    title: str
    category: str
    markets: tuple[MarketMetadata, ...]


@dataclass(frozen=True, slots=True)
class DiscoveryPage:
    events: tuple[EventMetadata, ...]
    cursor: str


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise KalshiDiscoveryError("Duplicate JSON field")
        result[key] = value
    return result


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise KalshiDiscoveryError("Expected JSON object")
    return value


def _text(value: object, *, allow_empty: bool = False) -> str:
    if (
        not isinstance(value, str)
        or (not value and not allow_empty)
        or len(value) > MAX_TEXT_LENGTH
    ):
        raise KalshiDiscoveryError("Invalid text field")
    return value


def _identifier(value: object) -> Identifier:
    try:
        return Identifier(_text(value))
    except DomainError:
        raise KalshiDiscoveryError("Invalid market identifier") from None


def _timestamp(value: object) -> datetime:
    text = _text(value)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise KalshiDiscoveryError("Invalid updated timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise KalshiDiscoveryError("Timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _market(raw: object, parent_ticker: Identifier) -> MarketMetadata:
    market = _object(raw)
    required = {
        "ticker",
        "event_ticker",
        "market_type",
        "title",
        "subtitle",
        "yes_sub_title",
        "no_sub_title",
        "status",
        "rules_primary",
        "rules_secondary",
        "updated_time",
    }
    if not required <= market.keys():
        raise KalshiDiscoveryError("Market missing required metadata")
    event_ticker = _identifier(market["event_ticker"])
    if event_ticker != parent_ticker:
        raise KalshiDiscoveryError("Market belongs to a different event")
    return MarketMetadata(
        _identifier(market["ticker"]),
        event_ticker,
        _text(market["market_type"]),
        _text(market["title"]),
        _text(market["subtitle"], allow_empty=True),
        _text(market["yes_sub_title"], allow_empty=True),
        _text(market["no_sub_title"], allow_empty=True),
        _text(market["status"]),
        _text(market["rules_primary"]),
        _text(market["rules_secondary"], allow_empty=True),
        _timestamp(market["updated_time"]),
    )


def _event(raw: object) -> EventMetadata:
    event = _object(raw)
    required = {"event_ticker", "title", "category", "markets"}
    if not required <= event.keys():
        raise KalshiDiscoveryError("Event missing required metadata")
    ticker = _identifier(event["event_ticker"])
    markets_raw = event["markets"]
    if not isinstance(markets_raw, list) or len(markets_raw) > MAX_MARKETS_PER_EVENT:
        raise KalshiDiscoveryError("Invalid or oversized market list")
    markets = tuple(_market(item, ticker) for item in markets_raw)
    tickers = [market.ticker for market in markets]
    if len(set(tickers)) != len(tickers):
        raise KalshiDiscoveryError("Duplicate market ticker")
    return EventMetadata(ticker, _text(event["title"]), _text(event["category"]), markets)


def parse_discovery_page(raw: str | bytes) -> DiscoveryPage:
    """Parse one `with_nested_markets` response page without approving mappings.

    Known fields needed by this adapter are required and validated. Other
    documented response fields are ignored, so unrelated schema additions do
    not change market identity. Duplicate JSON keys are always rejected.
    """
    try:
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        if not isinstance(encoded, bytes) or len(encoded) > MAX_RESPONSE_BYTES:
            raise KalshiDiscoveryError("Response exceeds size limit")
        response = _object(json.loads(encoded.decode("utf-8"), object_pairs_hook=_unique_object))
    except KalshiDiscoveryError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise KalshiDiscoveryError("Invalid discovery JSON") from None
    if not {"events", "cursor"} <= response.keys():
        raise KalshiDiscoveryError("Discovery response missing pagination fields")
    events_raw = response["events"]
    cursor = response["cursor"]
    if not isinstance(events_raw, list) or len(events_raw) > MAX_EVENTS:
        raise KalshiDiscoveryError("Invalid or oversized event list")
    if not isinstance(cursor, str) or len(cursor) > 4096:
        raise KalshiDiscoveryError("Invalid pagination cursor")
    events = tuple(_event(event) for event in events_raw)
    tickers = [event.ticker for event in events]
    if len(set(tickers)) != len(tickers):
        raise KalshiDiscoveryError("Duplicate event ticker")
    return DiscoveryPage(events, cursor)
