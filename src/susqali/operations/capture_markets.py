"""Select research capture identities from the audited registry, never approve rules."""

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from susqali.domain.values import MarketKey, Office, Party
from susqali.research.mappings import (
    MappingArtifactError,
    _object,
    _text,
    _unique_json,
    audit_mappings,
)

STATES = dict(
    zip(
        [
            "AL",
            "AK",
            "AZ",
            "AR",
            "CA",
            "CO",
            "CT",
            "DE",
            "FL",
            "GA",
            "HI",
            "ID",
            "IL",
            "IN",
            "IA",
            "KS",
            "KY",
            "LA",
            "ME",
            "MD",
            "MA",
            "MI",
            "MN",
            "MS",
            "MO",
            "MT",
            "NE",
            "NV",
            "NH",
            "NJ",
            "NM",
            "NY",
            "NC",
            "ND",
            "OH",
            "OK",
            "OR",
            "PA",
            "RI",
            "SC",
            "SD",
            "TN",
            "TX",
            "UT",
            "VT",
            "VA",
            "WA",
            "WV",
            "WI",
            "WY",
        ],
        [
            "Alabama",
            "Alaska",
            "Arizona",
            "Arkansas",
            "California",
            "Colorado",
            "Connecticut",
            "Delaware",
            "Florida",
            "Georgia",
            "Hawaii",
            "Idaho",
            "Illinois",
            "Indiana",
            "Iowa",
            "Kansas",
            "Kentucky",
            "Louisiana",
            "Maine",
            "Maryland",
            "Massachusetts",
            "Michigan",
            "Minnesota",
            "Mississippi",
            "Missouri",
            "Montana",
            "Nebraska",
            "Nevada",
            "New Hampshire",
            "New Jersey",
            "New Mexico",
            "New York",
            "North Carolina",
            "North Dakota",
            "Ohio",
            "Oklahoma",
            "Oregon",
            "Pennsylvania",
            "Rhode Island",
            "South Carolina",
            "South Dakota",
            "Tennessee",
            "Texas",
            "Utah",
            "Vermont",
            "Virginia",
            "Washington",
            "West Virginia",
            "Wisconsin",
            "Wyoming",
        ],
        strict=True,
    )
)


@dataclass(frozen=True, slots=True)
class CaptureMarket:
    market: MarketKey
    susq_market_id: str
    susq_title: str
    kalshi_ticker: str
    kalshi_title: str
    polymarket_id: str
    polymarket_title: str
    registry_sha256: str
    susq_settlement_date: str | None = None


def canonical_market_key(row: dict[str, object]) -> MarketKey:
    """Derive a key from audited registry metadata, never from a live fuzzy match."""
    underlying = _text(row["underlying"])
    house = re.fullmatch(r"([A-Z]{2})-([0-9]{2}) House race", underlying)
    if underlying in ("U.S. House", "U.S. Senate"):
        office = Office.HOUSE_CONTROL if underlying == "U.S. House" else Office.SENATE_CONTROL
        state, district = "US", None
    elif house and house[1] in STATES:
        office, state, district = Office.HOUSE, house[1], house[2]
    else:
        parts = underlying.rsplit(" ", 1)
        inverse = {name: code for code, name in STATES.items()}
        if len(parts) != 2 or parts[0] not in inverse or parts[1] not in ("Senate", "Governor"):
            raise MappingArtifactError("capture_canonical_identity_unverified")
        office = Office.SENATE if parts[1] == "Senate" else Office.GOVERNOR
        state, district = inverse[parts[0]], None
    return MarketKey(
        date.fromisoformat(_text(row["susq_election_date"])),
        office,
        state,
        district,
        Party(_text(row["party"]).lower()),
    )


def load_capture_markets(
    ids: tuple[str, ...],
    *,
    registry: Path = Path("config/market_mappings.json"),
    csv: Path = Path("research/market_mappings.csv"),
    maximum_markets: int = 4,
) -> tuple[CaptureMarket, ...]:
    if (
        type(maximum_markets) is not int
        or not 1 <= maximum_markets <= 224
        or not isinstance(ids, tuple)
        or not ids
        or len(ids) > maximum_markets
        or len(set(ids)) != len(ids)
        or any(not isinstance(i, str) or re.fullmatch(r"[0-9]{1,20}", i) is None for i in ids)
    ):
        raise MappingArtifactError("capture_selection_invalid")
    audit = audit_mappings(registry, csv)
    data = _object(json.loads(registry.read_bytes(), object_pairs_hook=_unique_json))
    rows = data["contracts"]
    assert isinstance(rows, list)
    selected: dict[str, CaptureMarket] = {}
    for value in rows:
        row = _object(value)
        identifier = str(row["susq_market_id"])
        if identifier not in ids:
            continue
        k, p = _object(row["kalshi"]), _object(row["polymarket"])
        if (
            row["automation_action"] != "eligible_after_rule_checksum"
            or k["status"] != "direct"
            or p["status"] != "direct"
            or row["susq_resolution_type"] != "Party Winner"
        ):
            raise MappingArtifactError("capture_mapping_requires_manual_review")
        key = canonical_market_key(row)
        k_ids, p_ids, p_titles = k["market_ids"], p["market_ids"], p["market_titles"]
        k_titles = k["market_titles"]
        assert isinstance(k_titles, list)
        assert isinstance(k_ids, list) and isinstance(p_ids, list) and isinstance(p_titles, list)
        selected[identifier] = CaptureMarket(
            key,
            identifier,
            _text(row["susq_title"]),
            _text(k_ids[0]),
            _text(k_titles[0]),
            _text(p_ids[0]),
            _text(p_titles[0]),
            audit.registry_sha256,
            _text(row["susq_settlement_date"]),
        )
    if set(selected) != set(ids):
        raise MappingArtifactError("capture_market_missing")
    return tuple(selected[i] for i in ids)
