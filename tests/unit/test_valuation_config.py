import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.app.captured_shadow import replay_captured
from susqali.domain.values import Identifier
from susqali.operations.config import ConfigurationError
from susqali.operations.research_config import load_research_config
from susqali.operations.valuation_config import ValuationPolicy
from susqali.simulation.recorded import RecordedEvent
from tests.integration.test_live_journal import event


@pytest.mark.parametrize(
    "before,after",
    [
        ('sigma_epsilon = "0.0001"', "sigma_epsilon = 0.0001"),
        ('sigma_epsilon = "0.0001"', 'sigma_epsilon = "0"'),
        ('sigma_epsilon = "0.0001"', 'sigma_epsilon = "NaN"'),
        ('kalshi_reliability = "1"', 'kalshi_reliability = "0"'),
        ('polymarket_reliability = "1"', 'polymarket_reliability = "-1"'),
        ("age_decay_tau_ms = 2500", "age_decay_tau_ms = true"),
        ("age_decay_tau_ms = 2500", "age_decay_tau_ms = 0"),
        ("decimal_precision = 50", "decimal_precision = 101"),
        ('floor = "1"', 'floor = "0"'),
        ('floor = "1"', 'floor = "1.1"'),
        ('spread_scale = "1"', 'spread_scale = "-1"'),
        ('disagreement_scale = "1"', 'disagreement_scale = "Infinity"'),
        ('staleness_scale = "1"', 'staleness_scale = "${CREDENTIAL}"'),
        ('minimum_edge = "1"', 'minimum_edge = "1.1"'),
        ("minimum_distinct_snapshots = 1", "minimum_distinct_snapshots = 0"),
        ("minimum_persistence_seconds = 0", "minimum_persistence_seconds = -1"),
        ("debounce_seconds = 0", "debounce_seconds = false"),
        ('uncertainty_aversion = "1"', 'uncertainty_aversion = "-1"'),
        ("[valuation.reference]", "[valuation.reference]\naccount_reconciled = true"),
        ("[valuation.reference]", '[valuation.reference]\napi_key = "private-sentinel"'),
        ("[valuation.edge]", '[valuation.edge]\nper_contract_cost = "0"'),
    ],
)
def test_valuation_config_rejects_inexact_invalid_or_authority_fields(
    repo_root: Path, tmp_path: Path, before: str, after: str
) -> None:
    path = tmp_path / "policy.toml"
    path.write_text((repo_root / "config/research.toml").read_text().replace(before, after))
    with pytest.raises(ConfigurationError) as exc:
        load_research_config(path)
    assert "private-sentinel" not in str(exc.value) and "CREDENTIAL" not in str(exc.value)


def test_legacy_artifact_defaults_are_explicit_and_replay_identically(
    repo_root: Path, tmp_path: Path
) -> None:
    original = (repo_root / "config/research.toml").read_text()
    legacy = tmp_path / "v1.toml"
    legacy.write_text(
        original.split("# Uncalibrated")[0].replace("schema_version = 2", "schema_version = 1")
    )
    old = load_research_config(legacy)
    new = load_research_config(repo_root / "config/research.toml")
    assert old == new and old.config_hash == new.config_hash
    assert old.valuation == ValuationPolicy.legacy()
    assert replay_captured((event(),), old).digest() == replay_captured((event(),), new).digest()
    summary = json.loads(json.dumps(new.public_summary()))
    assert summary["valuation"]["reference"]["sigma_epsilon"] == "0.0001"
    assert summary["valuation"]["estimator"] == "uncalibrated_reference_blend"
    with pytest.raises(ConfigurationError):
        replace(new, valuation=None)  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError):
        replace(new.valuation, edge=replace(new.valuation.edge, per_contract_cost=Decimal("0.1")))
    with pytest.raises(ConfigurationError):
        replace(new.valuation, reference=None)  # type: ignore[arg-type]


def test_configured_parameters_flow_into_replay_identity_and_stay_blocked(repo_root: Path) -> None:
    config = load_research_config(repo_root / "config/research.toml")
    observed = event()
    events = (
        observed,
        RecordedEvent(
            Identifier("policy-evaluation"),
            observed.at + timedelta(microseconds=1),
            "evaluate",
            observed.market,
        ),
    )
    baseline = replay_captured(events, config)
    policies = (
        replace(
            config.valuation,
            reference=replace(config.valuation.reference, sigma_epsilon=Decimal("0.002")),
        ),
        replace(
            config.valuation,
            uncertainty=replace(config.valuation.uncertainty, floor=Decimal("0.01")),
        ),
        replace(
            config.valuation, edge=replace(config.valuation.edge, minimum_edge=Decimal("0.01"))
        ),
        replace(config.valuation, timing=replace(config.valuation.timing, debounce_seconds=1)),
    )
    for policy in policies:
        changed = replace(config, valuation=policy)
        result = replay_captured(events, changed)
        assert changed.config_hash != config.config_hash
        assert result.config_hash != baseline.config_hash and result.digest() != baseline.digest()
        assert result.orders_submitted == 0
        assert {decision.reason for decision in result.decisions} == {"mapping_unapproved"}
