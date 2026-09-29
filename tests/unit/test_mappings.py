import json
from pathlib import Path
from typing import Any

import pytest

from susqali.research.mappings import MappingArtifactError, audit_mappings


def test_supplied_snapshot_is_consistent_but_not_live_approved(repo_root: Path) -> None:
    audit = audit_mappings(
        repo_root / "config/market_mappings.json", repo_root / "research/market_mappings.csv"
    )
    assert (audit.contracts, audit.races, audit.direct_both) == (237, 117, 224)
    assert (audit.eligible_after_rule_checksum, audit.manual_review, audit.excluded) == (220, 4, 13)
    assert audit.live_approved == 0
    assert len(audit.registry_sha256) == len(audit.csv_sha256) == 64


@pytest.fixture
def artifacts(repo_root: Path, tmp_path: Path) -> tuple[Path, Path, dict[str, Any]]:
    registry = tmp_path / "registry.json"
    csv_path = tmp_path / "registry.csv"
    registry.write_bytes((repo_root / "config/market_mappings.json").read_bytes())
    csv_path.write_bytes((repo_root / "research/market_mappings.csv").read_bytes())
    return registry, csv_path, json.loads(registry.read_text())


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate_id",
        "boolean_id",
        "duplicate_key",
        "reused_external",
        "missing_field",
        "wrong_scope",
        "wrong_date",
        "unknown_status",
        "empty_direct_leg",
        "unsafe_grade",
        "invalid_party",
        "wrong_action",
        "bad_shape",
        "bad_list",
        "bad_string",
        "duplicate_leg",
        "bad_title_count",
        "empty_contracts",
        "bad_date",
        "nondirect_eligible",
        "mixed_dates",
    ],
)
def test_corrupt_registries_fail_closed(
    artifacts: tuple[Path, Path, dict[str, Any]],
    mutation: str,
) -> None:
    registry, csv_path, data = artifacts
    a, b = data["contracts"][:2]
    match mutation:
        case "duplicate_id":
            b["susq_market_id"] = a["susq_market_id"]
        case "boolean_id":
            a["susq_market_id"] = True
        case "duplicate_key":
            b["party"] = a["party"]
        case "reused_external":
            b["kalshi"]["market_ids"] = a["kalshi"]["market_ids"]
        case "missing_field":
            del a["party"]
        case "wrong_scope":
            data["scope"]["susq_contracts"] += 1
        case "wrong_date":
            a["as_of"] = "bad"
        case "unknown_status":
            a["kalshi"]["status"] = "probably_direct"
        case "empty_direct_leg":
            a["kalshi"]["market_ids"] = []
        case "unsafe_grade":
            a["overall_grade"] = "A+"
        case "invalid_party":
            a["party"] = "Unknown"
        case "wrong_action":
            a["automation_action"] = "live_approved"
        case "bad_shape":
            a["kalshi"] = []
        case "bad_list":
            a["kalshi"]["market_ids"] = "ticker"
        case "bad_string":
            a["kalshi"]["event_ticker"] = 123
        case "duplicate_leg":
            a["kalshi"]["market_ids"] *= 2
        case "bad_title_count":
            a["polymarket"]["market_titles"] = []
        case "empty_contracts":
            data["contracts"] = []
        case "bad_date":
            data["generated_as_of"] = "not-a-date"
        case "nondirect_eligible":
            a["kalshi"]["status"] = "named_candidate_only"
        case "mixed_dates":
            a["as_of"] = "2026-09-27"
    registry.write_text(json.dumps(data))
    with pytest.raises(MappingArtifactError):
        audit_mappings(registry, csv_path)


@pytest.mark.parametrize("mutation", ["value", "row", "duplicate", "header", "missing_header"])
def test_csv_drift_is_rejected(artifacts: tuple[Path, Path, dict[str, Any]], mutation: str) -> None:
    registry, csv_path, _ = artifacts
    lines = csv_path.read_text().splitlines()
    match mutation:
        case "value":
            lines[1] = lines[1].replace("318", "9999")
        case "row":
            lines.pop()
        case "duplicate":
            lines[2] = lines[1]
        case "header":
            lines[0] += ",as_of"
        case "missing_header":
            lines = []
    csv_path.write_text("\n".join(lines))
    with pytest.raises(MappingArtifactError):
        audit_mappings(registry, csv_path)


def test_missing_and_invalid_json(tmp_path: Path) -> None:
    registry, csv_path = tmp_path / "bad.json", tmp_path / "bad.csv"
    with pytest.raises(MappingArtifactError):
        audit_mappings(registry, csv_path)
    registry.write_text('{"duplicate": 1, "duplicate": 2}')
    csv_path.write_text("")
    with pytest.raises(MappingArtifactError):
        audit_mappings(registry, csv_path)
    registry.write_text("{")
    with pytest.raises(MappingArtifactError):
        audit_mappings(registry, csv_path)
