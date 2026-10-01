"""Bounded public-page contract terms unavailable in the scoped API schema."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime

from susqali.adapters.public_http import PublicReadError
from susqali.adapters.streaming import _unique
from susqali.domain.values import MarketKey, Office, Party, utc
from susqali.operations.capture_markets import STATES


@dataclass(frozen=True, slots=True)
class ElectionTerms:
    material_json: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.material_json.encode()).hexdigest()


def parse_election_terms(
    raw: bytes, *, market_id: str, title: str, tournament_id: str, market: MarketKey
) -> ElectionTerms:
    """Read data, never execute page scripts; refuse ambiguous/mutated identities."""
    if len(raw) > 1_000_000:
        raise PublicReadError("susq_rule_page_oversized")
    decoder = json.JSONDecoder(object_pairs_hook=_unique)
    try:
        html = raw.decode("utf-8")
        chunks = []
        for match in re.finditer(r"self\.__next_f\.push\(", html):
            value, _ = decoder.raw_decode(html, match.end())
            if (
                isinstance(value, list)
                and len(value) == 2
                and value[0] == 1
                and isinstance(value[1], str)
            ):
                chunks.append(value[1])
        candidates: list[dict[str, object]] = []
        visited = 0

        def walk(value: object, depth: int = 0) -> None:
            nonlocal visited
            visited += 1
            if depth > 64 or visited > 20000:
                raise PublicReadError("susq_rule_page_structure_limit")
            if isinstance(value, dict):
                if str(value.get("id")) == market_id and "rootNode" in value:
                    candidates.append(value)
                for item in value.values():
                    walk(item, depth + 1)
            elif isinstance(value, list):
                for item in value:
                    walk(item, depth + 1)
            elif isinstance(value, str) and value.startswith(("{", "[")):
                try:
                    nested = decoder.decode(value)
                except json.JSONDecodeError:
                    return
                walk(nested, depth + 1)

        for line in "".join(chunks).splitlines():
            if ":" not in line:
                continue
            _, body = line.split(":", 1)
            try:
                value = decoder.decode(body)
            except json.JSONDecodeError:
                continue
            walk(value)
        if len(candidates) != 1:
            raise PublicReadError("susq_rule_identity_ambiguous")
        candidate = candidates[0]
        node, assignments = candidate.get("rootNode"), candidate.get("tournaments")
        if (
            candidate.get("title") != title
            or not isinstance(node, dict)
            or not isinstance(assignments, list)
            or sum(
                isinstance(t, dict)
                and t.get("id") == tournament_id
                and t.get("slug") == "midterm-elections"
                for t in assignments
            )
            != 1
            or node.get("nodeType") != "contract"
            or node.get("marketId") != int(market_id)
            or node.get("title") != title
            or node.get("contractType") != "Election Outcome"
            or node.get("settlementOptions") != ["YES"]
            or node.get("settledWith") is not None
        ):
            raise PublicReadError("susq_rule_scope_or_shape_changed")
        details = node.get("contractDetails")
        if not isinstance(details, dict) or set(details) != {
            "contractType",
            "electionDate",
            "officeLevel",
            "raceId",
            "stageId",
            "usState",
            "raceName",
            "raceStage",
            "winnerName",
            "resolutionType",
        }:
            raise PublicReadError("susq_election_terms_missing")
        if any(not isinstance(v, str) or not 1 <= len(v) <= 256 for v in details.values()):
            raise PublicReadError("susq_election_terms_invalid")
        # Start with the verified direct House shape; other offices need fresh samples.
        if market.office is not Office.HOUSE or market.district is None:
            raise PublicReadError("susq_rule_office_unverified")
        party = {Party.DEMOCRATIC: "Democratic Party", Party.REPUBLICAN: "Republican Party"}
        expected_race = f"U.S. House {STATES[market.jurisdiction]} District {int(market.district)}"
        if (
            details["electionDate"] != market.election_date.isoformat()
            or details["usState"] != market.jurisdiction
            or details["raceName"] != expected_race
            or details["winnerName"] != party.get(market.party)
            or details["resolutionType"] != "Party Winner"
            or details["raceStage"] != "General"
            or details["officeLevel"] != "Federal"
            or details["contractType"] != "Election Outcome"
            or any(re.fullmatch(r"[0-9]{1,20}", details[k]) is None for k in ("raceId", "stageId"))
        ):
            raise PublicReadError("susq_election_identity_changed")
        at = utc(datetime.fromisoformat(str(node["settlementDate"]).replace("Z", "+00:00")))
        if at.date() < market.election_date:
            raise PublicReadError("susq_settlement_precedes_election")
        material = {
            "market_id": market_id,
            "market_key": market.stable_key(),
            "title": title,
            "tournament_id": tournament_id,
            "contract_details": details,
            "settlement_date": at.isoformat(),
            "settlement_options": ["YES"],
        }
        return ElectionTerms(json.dumps(material, sort_keys=True, separators=(",", ":")))
    except PublicReadError:
        raise
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise PublicReadError("susq_rule_page_invalid") from None
