"""Bounded, versioned canonical recordings for full bot simulation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Venue, utc
from susqali.simulation.bot import BotSimulationError


@dataclass(frozen=True, slots=True)
class RecordedEvent:
    event_id: Identifier
    at: datetime
    kind: str
    market: MarketKey
    quote: MarketDataQuote | None = None
    venue: Venue | None = None
    venue_market_id: Identifier | None = None
    outcome_yes: bool | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.event_id, Identifier) or not isinstance(self.market, MarketKey):
            raise BotSimulationError("Recording requires canonical identities")
        object.__setattr__(self, "at", utc(self.at))
        if self.kind in ("snapshot", "update"):
            if not isinstance(self.quote, MarketDataQuote) or self.quote.market != self.market:
                raise BotSimulationError("Quote recording requires matching canonical quote")
            if self.quote.received_timestamp > self.at or self.quote.event_id != self.event_id:
                raise BotSimulationError("Quote recording identity or receipt time conflicts")
            if any(
                value is not None for value in (self.venue, self.venue_market_id, self.outcome_yes)
            ):
                raise BotSimulationError("Quote recording carries unrelated fields")
        elif self.kind == "disconnect":
            if not isinstance(self.venue, Venue) or not isinstance(
                self.venue_market_id, Identifier
            ):
                raise BotSimulationError("Disconnect requires venue and stream identity")
            if self.quote is not None or self.outcome_yes is not None:
                raise BotSimulationError("Disconnect carries unrelated fields")
        elif self.kind == "settlement":
            if type(self.outcome_yes) is not bool:
                raise BotSimulationError("Settlement requires an explicit outcome")
            if any(value is not None for value in (self.quote, self.venue, self.venue_market_id)):
                raise BotSimulationError("Settlement carries unrelated fields")
        elif self.kind == "evaluate":
            if any(
                value is not None
                for value in (self.quote, self.venue, self.venue_market_id, self.outcome_yes)
            ):
                raise BotSimulationError("Evaluation carries unrelated fields")
        else:
            raise BotSimulationError("Unsupported recording event kind")


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise BotSimulationError("Recording requires JSON objects")
    return dict(value)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise BotSimulationError("Recording requires string fields")
    return value


def _integer(value: object) -> int:
    if type(value) is not int:
        raise BotSimulationError("Recording requires integer fields")
    return value


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise BotSimulationError("Duplicate recording JSON field")
        result[key] = value
    return result


def _market(value: object) -> MarketKey:
    parts = _text(value).split("|")
    if len(parts) != 6:
        raise BotSimulationError("Recording market key is malformed")
    day, office, jurisdiction, district, party, variant = parts
    return MarketKey(
        date.fromisoformat(day),
        Office(office),
        jurisdiction,
        None if district == "-" else district,
        Party(party),
        variant,
    )


def _parse(value: object) -> RecordedEvent:
    from decimal import Decimal

    raw = _object(value)
    base = {"schema_version", "event_id", "at", "kind", "market_key"}
    kind = _text(raw.get("kind"))
    additional = (
        {"quote"}
        if kind in ("snapshot", "update")
        else (
            {"venue", "venue_market_id"}
            if kind == "disconnect"
            else ({"outcome_yes"} if kind == "settlement" else set())
        )
    )
    if set(raw) != base | additional or _integer(raw["schema_version"]) != 1:
        raise BotSimulationError("Recording schema or fields are unsupported")
    event_id = Identifier(_text(raw["event_id"]))
    market = _market(raw["market_key"])
    at = datetime.fromisoformat(_text(raw["at"]))
    quote = None
    if kind in ("snapshot", "update"):
        item = _object(raw["quote"])
        fields = {
            "venue",
            "venue_market_id",
            "bid_ticks",
            "ask_ticks",
            "bid_size",
            "ask_size",
            "event_timestamp",
            "received_timestamp",
            "status",
            "sequence",
        }
        if set(item) != fields:
            raise BotSimulationError("Recording quote fields are unsupported")
        quote = MarketDataQuote(
            event_id,
            market,
            Venue(_text(item["venue"])),
            Identifier(_text(item["venue_market_id"])),
            Price(_integer(item["bid_ticks"])) if item["bid_ticks"] is not None else None,
            Price(_integer(item["ask_ticks"])) if item["ask_ticks"] is not None else None,
            Decimal(_text(item["bid_size"])),
            Decimal(_text(item["ask_size"])),
            datetime.fromisoformat(_text(item["event_timestamp"])),
            datetime.fromisoformat(_text(item["received_timestamp"])),
            SourceStatus(_text(item["status"])),
            _integer(item["sequence"]) if item["sequence"] is not None else None,
        )
    outcome = raw.get("outcome_yes")
    if outcome is not None and type(outcome) is not bool:
        raise BotSimulationError("Recording outcome must be boolean")
    return RecordedEvent(
        event_id,
        at,
        kind,
        market,
        quote,
        Venue(_text(raw["venue"])) if kind == "disconnect" else None,
        Identifier(_text(raw["venue_market_id"])) if kind == "disconnect" else None,
        outcome if isinstance(outcome, bool) else None,
    )


def load_bot_recording(path: Path) -> tuple[tuple[RecordedEvent, ...], str]:
    """Reject the whole bounded JSONL recording on malformed or ambiguous input."""
    try:
        with path.open("rb") as handle:
            payload = handle.read(5_000_001)
        lines = payload.decode("utf-8").splitlines()
        if (
            len(payload) > 5_000_000
            or not lines
            or len(lines) > 10_000
            or any(not line.strip() for line in lines)
        ):
            raise BotSimulationError("Recording size or event count is invalid")
        events = tuple(_parse(json.loads(line, object_pairs_hook=_unique)) for line in lines)
        return events, hashlib.sha256(payload).hexdigest()
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
        raise BotSimulationError("Cannot load a valid bot recording") from exc
