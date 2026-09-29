"""Validate the supplied research export. This never approves live mappings."""

import csv
import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path


class MappingArtifactError(ValueError):
    """A research artifact is malformed or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class MappingAudit:
    contracts: int
    races: int
    direct_both: int
    eligible_after_rule_checksum: int
    manual_review: int
    excluded: int
    registry_sha256: str
    csv_sha256: str
    live_approved: int = 0


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise MappingArtifactError("Expected a JSON object")
    return dict(value)


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MappingArtifactError("Expected a nonempty string")
    return value


def _ids(value: object) -> list[str]:
    if not isinstance(value, list):
        raise MappingArtifactError("Expected a market ID list")
    result = [_text(item) for item in value]
    if len(set(result)) != len(result):
        raise MappingArtifactError("Duplicate market IDs within a leg")
    return result


def _unique_json(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise MappingArtifactError("Duplicate JSON object key")
        result[key] = value
    return result


def audit_mappings(registry_path: Path, csv_path: Path) -> MappingAudit:
    """Check every exported CSV field, identities, scope, and exclusion policy.

    Hashes identify this exact input snapshot, not resolution-rule equivalence.
    The authoritative specification permits control legs after fresh validation;
    the research artifact's more conservative manual-review flag is preserved.
    """
    try:
        registry_bytes, csv_bytes = registry_path.read_bytes(), csv_path.read_bytes()
        registry = _object(json.loads(registry_bytes, object_pairs_hook=_unique_json))
        with csv_path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle, strict=True)
            rows = list(reader)
            fieldnames = reader.fieldnames
        return _audit(registry, rows, fieldnames, registry_bytes, csv_bytes)
    except (OSError, UnicodeError, json.JSONDecodeError, csv.Error, KeyError, TypeError):
        raise MappingArtifactError("Cannot read consistent mapping artifacts") from None


def _audit(
    registry: dict[str, object],
    rows: list[dict[str, str]],
    fieldnames: Sequence[str] | None,
    registry_bytes: bytes,
    csv_bytes: bytes,
) -> MappingAudit:
    as_of = _text(registry["generated_as_of"])
    try:
        date.fromisoformat(as_of)
    except ValueError:
        raise MappingArtifactError("Invalid snapshot date") from None
    contracts = registry["contracts"]
    scope = _object(registry["scope"])
    if not isinstance(contracts, list) or not contracts:
        raise MappingArtifactError("Expected a nonempty contract list")
    if len(rows) != len(contracts) or not fieldnames or len(set(fieldnames)) != len(fieldnames):
        raise MappingArtifactError("CSV row count or header is inconsistent")
    by_id = {row.get("susq_market_id"): row for row in rows}
    if len(by_id) != len(rows):
        raise MappingArtifactError("Duplicate CSV contract ID")
    seen: set[int] = set()
    keys: set[tuple[str, str]] = set()
    venue_ids: dict[str, set[str]] = {"kalshi": set(), "polymarket": set()}
    actions: Counter[str] = Counter()
    direct_both = 0
    for value in contracts:
        contract = _object(value)
        identifier = contract["susq_market_id"]
        if type(identifier) is not int or identifier <= 0 or identifier in seen:
            raise MappingArtifactError("Invalid or duplicate Susquehanna ID")
        seen.add(identifier)
        key = (_text(contract["underlying"]), _text(contract["party"]))
        if key in keys or key[1] not in ("Democratic", "Republican", "Independent"):
            raise MappingArtifactError("Invalid or duplicate race/party key")
        keys.add(key)
        exported = {
            name: str(contract[name])
            for name in (
                "as_of",
                "underlying",
                "party",
                "susq_market_id",
                "susq_title",
                "susq_url",
                "susq_settlement_date",
                "overall_grade",
                "automation_action",
            )
        }
        if contract["as_of"] != as_of:
            raise MappingArtifactError("Mixed snapshot dates")
        direct = True
        for venue in ("kalshi", "polymarket"):
            leg = _object(contract[venue])
            status = _text(leg["status"])
            valid_statuses = (
                {"direct", "synthetic_combo", "synthetic_candidate_basket", "named_candidate_only"}
                if venue == "kalshi"
                else {"direct", "candidate_only_event"}
            )
            if status not in valid_statuses:
                raise MappingArtifactError("Unknown mapping status")
            ids = _ids(leg["market_ids"])
            titles = _ids(leg["market_titles"])
            if len(ids) != len(titles) or (status == "direct" and len(ids) != 1):
                raise MappingArtifactError("Invalid external market leg cardinality")
            if status == "direct":
                if venue_ids[venue].intersection(ids):
                    raise MappingArtifactError("Reused direct external market ID")
                venue_ids[venue].update(ids)
            else:
                direct = False
            for name in ("status", "grade", "event_url", "note"):
                exported[f"{venue}_{name}"] = _text(leg[name])
            event_field = "event_ticker" if venue == "kalshi" else "event_id"
            exported[f"{venue}_{event_field}"] = _text(leg[event_field])
            exported[f"{venue}_market_ids"] = ";".join(ids)
            if venue == "kalshi":
                formula = leg["formula"]
                exported["kalshi_formula"] = "" if formula is None else _text(formula)
        action, grade = contract["automation_action"], contract["overall_grade"]
        expected = {
            "A-": "eligible_after_rule_checksum",
            "B": "manual_review_control_definition",
            "C": "exclude_from_automatic_reference",
        }
        if not isinstance(grade, str) or grade not in expected or action != expected[grade]:
            raise MappingArtifactError("Grade and automation policy disagree")
        if direct != (grade in ("A-", "B")):
            raise MappingArtifactError("Nondirect references cannot be eligible")
        actions[expected[grade]] += 1
        direct_both += int(direct)
        if set(fieldnames) != set(exported) or by_id.get(str(identifier)) != exported:
            raise MappingArtifactError("CSV and JSON export disagree")
    races = len({race for race, _ in keys})
    if (
        type(scope.get("susq_contracts")) is not int
        or type(scope.get("susq_underlying_races")) is not int
        or scope["susq_contracts"] != len(contracts)
        or scope["susq_underlying_races"] != races
    ):
        raise MappingArtifactError("Declared scope differs from artifact contents")
    return MappingAudit(
        len(contracts),
        races,
        direct_both,
        actions["eligible_after_rule_checksum"],
        actions["manual_review_control_definition"],
        actions["exclude_from_automatic_reference"],
        hashlib.sha256(registry_bytes).hexdigest(),
        hashlib.sha256(csv_bytes).hexdigest(),
    )
