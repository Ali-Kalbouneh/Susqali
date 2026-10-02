"""Watch the entire competition, including contracts excluded from reference trading."""

import json
from dataclasses import dataclass
from pathlib import Path

from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.domain.values import MarketKey
from susqali.operations.capture_markets import canonical_market_key
from susqali.research.mappings import _object, _text, _unique_json, audit_mappings


@dataclass(frozen=True, slots=True)
class CompetitionMarket:
    market: MarketKey | None
    susq_market_id: str
    susq_title: str
    registry_sha256: str
    reference_classification: str


def load_competition_markets(
    *,
    registry: Path = Path("config/market_mappings.json"),
    csv: Path = Path("research/market_mappings.csv"),
) -> tuple[CompetitionMarket, ...]:
    audit = audit_mappings(registry, csv)
    data = _object(json.loads(registry.read_bytes(), object_pairs_hook=_unique_json))
    rows = data["contracts"]
    assert isinstance(rows, list)
    return tuple(
        CompetitionMarket(
            canonical_market_key(row) if row["susq_election_date"] is not None else None,
            str(row["susq_market_id"]),
            _text(row["susq_title"]),
            audit.registry_sha256,
            _text(row["automation_action"]),
        )
        for value in rows
        for row in (_object(value),)
    )


def competition_coverage(
    catalog: TournamentCatalog,
    watchlist: tuple[CompetitionMarket, ...],
) -> dict[str, object]:
    """Count fresh exact identities. Coverage does not approve any mapping."""
    current = {m.market_id.value: m for m in catalog.markets}
    expected = {m.susq_market_id: m for m in watchlist}
    missing = sorted(expected.keys() - current.keys())
    extra = sorted(current.keys() - expected.keys())
    changed = sorted(
        identifier
        for identifier in expected.keys() & current.keys()
        if current[identifier].title != expected[identifier].susq_title
    )
    return {
        "event": "competition_catalog_checked",
        "catalog_markets": len(current),
        "catalog_pages": catalog.pages,
        "registry_markets": len(expected),
        "open_markets": sum(m.status == "open" for m in catalog.markets),
        "missing_market_ids": missing,
        "new_market_ids": extra,
        "changed_market_ids": changed,
        "catalog_matches_registry": not (missing or extra or changed),
        "mapping_approved": False,
        "order_submission_available": False,
    }
