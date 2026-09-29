"""Versioned synthetic observation replay, without strategy or execution authority."""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from susqali.domain.events import QuoteEvent, SourceStatus
from susqali.domain.values import (
    DomainError,
    Identifier,
    MarketKey,
    Office,
    Party,
    Price,
    Quantity,
    Venue,
    utc,
)
from susqali.operations.config import AppConfig, Mode

REPLAY_VERSION = "foundation-observer-v2"
MAX_BYTES = 5_000_000
MAX_EVENTS = 10_000


class ReplayError(ValueError):
    """Invalid or inconsistent replay input; no partial result is published."""


@dataclass(frozen=True, slots=True)
class ReplayInput:
    quote: QuoteEvent
    evaluated_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.quote, QuoteEvent):
            raise ReplayError("Replay requires a validated canonical quote")
        object.__setattr__(self, "evaluated_at", utc(self.evaluated_at))


@dataclass(frozen=True, slots=True)
class Observation:
    event_id: str
    market_key: str
    venue: str
    evaluated_at: str
    reason: str
    best_bid_ticks: int | None
    best_ask_ticks: int | None


@dataclass(frozen=True, slots=True)
class ReplayResult:
    version: str
    config_hash: str
    unique_events: int
    duplicates: int
    observed: int
    rejected: int
    observations: tuple[Observation, ...]
    orders_submitted: int = 0

    def digest(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()


def replay(events: Iterable[ReplayInput], config: AppConfig) -> ReplayResult:
    """Pure deterministic fold with duplicate/conflict/order checks.

    Each input carries a canonical quote and an explicit evaluation time. Restart
    this stateless tool by replaying the same input, not by restoring live orders.
    Sequence gaps fail the whole replay; this is not a venue resnapshot algorithm.
    """
    # Raw IDs may be scoped by venue and market. Include both scopes so unrelated
    # feed events never collide; only identical delivery within one stream dedupes.
    seen: dict[tuple[Venue, Identifier, Identifier], ReplayInput] = {}
    sequences: dict[tuple[Venue, Identifier], int] = {}
    previous_time: datetime | None = None
    observations: list[Observation] = []
    duplicates = 0
    for index, event in enumerate(events):
        if index >= MAX_EVENTS or not isinstance(event, ReplayInput):
            raise ReplayError("Invalid replay event or event limit exceeded")
        quote = event.quote
        deduplication_key = (quote.venue, quote.venue_market_id, quote.event_id)
        previous = seen.get(deduplication_key)
        if previous is not None:
            if previous != event:
                raise ReplayError("Conflicting duplicate event ID")
            duplicates += 1
            continue
        seen[deduplication_key] = event
        if previous_time is not None and event.evaluated_at < previous_time:
            raise ReplayError("Evaluation clock moved backwards")
        previous_time = event.evaluated_at
        stream = (quote.venue, quote.venue_market_id)
        if quote.sequence is not None:
            prior_sequence = sequences.get(stream)
            if prior_sequence is not None and quote.sequence != prior_sequence + 1:
                raise ReplayError("Sequence gap or out-of-order event")
            sequences[stream] = quote.sequence
        if config.mode == Mode.HALTED:
            reason = "halted"
        elif not quote.is_fresh(event.evaluated_at, config.maximum_reference_age_ms):
            reason = "stale_or_unhealthy"
        elif (
            quote.best_bid is None
            or quote.best_ask is None
            or quote.bid_size.units == 0
            or quote.ask_size.units == 0
        ):
            reason = "incomplete_book"
        else:
            reason = "observed"
        observations.append(
            Observation(
                quote.event_id.value,
                quote.market.stable_key(),
                quote.venue.value,
                event.evaluated_at.isoformat(),
                reason,
                quote.best_bid.ticks if quote.best_bid is not None else None,
                quote.best_ask.ticks if quote.best_ask is not None else None,
            )
        )
    observed = sum(item.reason == "observed" for item in observations)
    return ReplayResult(
        REPLAY_VERSION,
        config.config_hash,
        len(seen),
        duplicates,
        observed,
        len(seen) - observed,
        tuple(observations),
    )


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ReplayError("Expected a JSON object")
    return dict(value)


def _integer(value: object) -> int:
    if type(value) is not int:
        raise ReplayError("Expected an integer")
    return value


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise ReplayError("Expected a string")
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ReplayError("Duplicate JSON object field")
        result[key] = value
    return result


def _parse(value: object) -> ReplayInput:
    raw = _object(value)
    expected = {
        "schema_version",
        "event_id",
        "market",
        "venue",
        "venue_market_id",
        "bid_ticks",
        "ask_ticks",
        "bid_size",
        "ask_size",
        "event_timestamp",
        "received_timestamp",
        "evaluated_at",
        "status",
        "sequence",
    }
    if set(raw) != expected or _integer(raw["schema_version"]) != 1:
        raise ReplayError("Unsupported event fields or schema version")
    market = _object(raw["market"])
    if set(market) != {"election_date", "office", "jurisdiction", "district", "party", "variant"}:
        raise ReplayError("Unsupported market fields")
    return ReplayInput(
        QuoteEvent(
            Identifier(_string(raw["event_id"])),
            MarketKey(
                date.fromisoformat(_string(market["election_date"])),
                Office(_string(market["office"])),
                _string(market["jurisdiction"]),
                None if market["district"] is None else _string(market["district"]),
                Party(_string(market["party"])),
                _string(market["variant"]),
            ),
            Venue(_string(raw["venue"])),
            Identifier(_string(raw["venue_market_id"])),
            None if raw["bid_ticks"] is None else Price(_integer(raw["bid_ticks"])),
            None if raw["ask_ticks"] is None else Price(_integer(raw["ask_ticks"])),
            Quantity(_integer(raw["bid_size"])),
            Quantity(_integer(raw["ask_size"])),
            datetime.fromisoformat(_string(raw["event_timestamp"])),
            datetime.fromisoformat(_string(raw["received_timestamp"])),
            SourceStatus(_string(raw["status"])),
            None if raw["sequence"] is None else _integer(raw["sequence"]),
        ),
        datetime.fromisoformat(_string(raw["evaluated_at"])),
    )


def load_replay(path: Path) -> tuple[tuple[ReplayInput, ...], str]:
    """Read bounded UTF-8 JSONL; reject the entire file on any invalid record."""
    try:
        with path.open("rb") as handle:
            payload = handle.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise ReplayError("Replay file exceeds foundation size limit")
        lines = payload.decode("utf-8").splitlines()
        if not lines or len(lines) > MAX_EVENTS or any(not line.strip() for line in lines):
            raise ReplayError("Empty or oversized replay")
        events = tuple(_parse(json.loads(line, object_pairs_hook=_unique_object)) for line in lines)
        return events, hashlib.sha256(payload).hexdigest()
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, DomainError):
        raise ReplayError("Cannot read a valid canonical replay") from None
