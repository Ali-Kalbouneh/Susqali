import json
from pathlib import Path

import pytest

from susqali.domain.values import Office, Party
from susqali.operations.capture_markets import load_capture_markets
from susqali.research.mappings import MappingArtifactError


def test_all_eligible_research_identities_load_in_bounded_batches(repo_root: Path) -> None:
    rows = json.loads((repo_root / "config/market_mappings.json").read_bytes())["contracts"]
    ids = tuple(
        str(row["susq_market_id"])
        for row in rows
        if row["automation_action"] == "eligible_after_rule_checksum"
    )
    loaded = tuple(
        item for i in range(0, len(ids), 4) for item in load_capture_markets(ids[i : i + 4])
    )
    assert len(loaded) == 220 and len({m.market for m in loaded}) == 220
    assert {m.market.office for m in loaded} == {Office.HOUSE, Office.SENATE, Office.GOVERNOR}
    d, r = load_capture_markets(("318", "319"))
    assert d.market.party is Party.DEMOCRATIC and r.market.party is Party.REPUBLICAN
    assert d.market.district == "02" and d.market.jurisdiction == "AL"
    assert d.polymarket_id == "1280801" and r.polymarket_id == "1280800"
    assert d.registry_sha256 == r.registry_sha256
    excluded = next(
        str(row["susq_market_id"])
        for row in rows
        if row["automation_action"] != "eligible_after_rule_checksum"
    )
    with pytest.raises(MappingArtifactError):
        load_capture_markets((excluded,))


@pytest.mark.parametrize(
    "ids", [(), ("318", "318"), ("bad",), ("0",), tuple(str(i) for i in range(9))]
)
def test_capture_selection_rejects_ambiguity_unbounded_or_missing(ids: tuple[str, ...]) -> None:
    with pytest.raises(MappingArtifactError):
        load_capture_markets(ids)


def test_explicit_whole_competition_scope_retains_all_eligible_identities(repo_root: Path) -> None:
    rows = json.loads((repo_root / "config/market_mappings.json").read_bytes())["contracts"]
    ids = tuple(
        str(row["susq_market_id"])
        for row in rows
        if row["automation_action"] == "eligible_after_rule_checksum"
    )
    selected = load_capture_markets(ids, maximum_markets=224)
    assert len(selected) == 220
    assert tuple(row.susq_market_id for row in selected) == ids
    assert len({row.market for row in selected}) == 220
    for identifier in ("151", "152", "153", "154", "368", "276"):
        with pytest.raises(MappingArtifactError):
            load_capture_markets((identifier,), maximum_markets=224)


@pytest.mark.parametrize("limit", [True, 0, -1, 225, 1.5, "224"])
def test_capture_scope_limit_is_typed_and_bounded(limit: object) -> None:
    with pytest.raises(MappingArtifactError):
        load_capture_markets(("318",), maximum_markets=limit)  # type: ignore[arg-type]
