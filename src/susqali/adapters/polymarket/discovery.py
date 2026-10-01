"""Strict parser for Polymarket Gamma market details; no network client."""

from __future__ import annotations

import json
from dataclasses import dataclass

from susqali.domain.values import DomainError, Identifier

MAX_RESPONSE_BYTES = 1_000_000
MAX_TEXT_LENGTH = 20_000


class PolymarketDiscoveryError(ValueError):
    """Invalid market discovery data; raw response values are not echoed."""


@dataclass(frozen=True, slots=True)
class PolymarketMarket:
    market_id: Identifier
    condition_id: Identifier
    yes_token_id: Identifier
    no_token_id: Identifier
    slug: str | None
    question: str | None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PolymarketDiscoveryError("Duplicate JSON field")
        result[key] = value
    return result


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise PolymarketDiscoveryError("Expected JSON object")
    return value


def _identifier(value: object) -> Identifier:
    if not isinstance(value, str):
        raise PolymarketDiscoveryError("Expected string identifier")
    try:
        return Identifier(value)
    except DomainError:
        raise PolymarketDiscoveryError("Invalid market identifier") from None


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_TEXT_LENGTH:
        raise PolymarketDiscoveryError("Invalid optional text field")
    return value


def _token_pair(value: object) -> tuple[Identifier, Identifier]:
    if not isinstance(value, str):
        raise PolymarketDiscoveryError("Expected encoded CLOB token ID pair")
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        raise PolymarketDiscoveryError("Invalid encoded CLOB token ID pair") from None
    if not isinstance(decoded, list) or len(decoded) != 2:
        raise PolymarketDiscoveryError("Expected YES/NO token ID pair")
    return _identifier(decoded[0]), _identifier(decoded[1])


def parse_market(raw: str | bytes) -> PolymarketMarket:
    """Parse a binary Gamma market; never infer outcome identity from its title."""
    try:
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        if not isinstance(encoded, bytes) or len(encoded) > MAX_RESPONSE_BYTES:
            raise PolymarketDiscoveryError("Response exceeds size limit")
        market = _object(json.loads(encoded.decode("utf-8"), object_pairs_hook=_unique_object))
    except PolymarketDiscoveryError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise PolymarketDiscoveryError("Invalid market discovery JSON") from None

    if not {"id", "conditionId"} <= market.keys():
        raise PolymarketDiscoveryError("Market missing identity fields")
    market_id = _identifier(market["id"])
    condition_id = _identifier(market["conditionId"])
    yes_token: Identifier | None = None
    no_token: Identifier | None = None

    # Gamma's REST detail schema encodes [YES, NO] as JSON text.
    if "clobTokenIds" in market and market["clobTokenIds"] is not None:
        yes_token, no_token = _token_pair(market["clobTokenIds"])
    # The current public SDK model exposes outcome-tagged token IDs directly.
    outcome_labels = market.get("outcomes")
    if isinstance(outcome_labels, str):
        try:
            labels = json.loads(outcome_labels)
        except json.JSONDecodeError:
            raise PolymarketDiscoveryError("Invalid encoded outcome labels") from None
        if labels not in (["Yes", "No"], ["No", "Yes"]):
            raise PolymarketDiscoveryError("Expected explicit binary outcome labels")
        if labels == ["No", "Yes"]:
            yes_token, no_token = no_token, yes_token
        market = {**market, "outcomes": None}
    if "outcomes" in market and market["outcomes"] is not None:
        outcomes = _object(market["outcomes"])
        yes_outcome = _object(outcomes.get("yes"))
        no_outcome = _object(outcomes.get("no"))
        direct_yes = _identifier(yes_outcome.get("token_id", yes_outcome.get("tokenId")))
        direct_no = _identifier(no_outcome.get("token_id", no_outcome.get("tokenId")))
        if (yes_token is not None and yes_token != direct_yes) or (
            no_token is not None and no_token != direct_no
        ):
            raise PolymarketDiscoveryError("Conflicting outcome token IDs")
        yes_token, no_token = direct_yes, direct_no
    if yes_token is None or no_token is None or yes_token == no_token:
        raise PolymarketDiscoveryError("Binary outcome token IDs are unavailable")
    return PolymarketMarket(
        market_id,
        condition_id,
        yes_token,
        no_token,
        _optional_text(market.get("slug")),
        _optional_text(market.get("question")),
    )
