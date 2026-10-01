import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.operations.config import ConfigurationError
from susqali.operations.research_config import load_research_config
from susqali.research.replay import MeasurementPolicy
from susqali.simulation.fills import QueueModel


def test_public_research_policy_is_explicit_and_stable(repo_root: Path) -> None:
    config = load_research_config(repo_root / "config/research.toml")
    assert config.simulated_starting_balance == Decimal(100000)
    assert config.queue_model is QueueModel.CONSERVATIVE
    assert config.costs.fee_per_share == Decimal("0.002")
    assert config.measurement.horizons_ms == (1000, 5000, 30000, 300000, 3600000)
    assert (
        load_research_config(repo_root / "config/research.toml").config_hash == config.config_hash
    )
    public = json.loads(json.dumps(config.public_summary()))
    assert public["promotion_available"] is False
    assert public["order_submission_available"] is False
    for changed in (
        replace(config, simulated_starting_balance=Decimal(1)),
        replace(config, queue_model=QueueModel.OPTIMISTIC),
        replace(config, costs=replace(config.costs, fee_per_order=Decimal(1))),
        replace(config, measurement=MeasurementPolicy((1000,), 1000, 5000)),
    ):
        assert changed.config_hash != config.config_hash


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("schema_version = 1", "schema_version = true"),
        ("schema_version = 1", "schema_version = 2"),
        ("schema_version = 1", 'schema_version = 1\napi_key = "do-not-echo-secret"'),
        ('simulated_starting_balance = "100000"', "simulated_starting_balance = 100000.0"),
        ('simulated_starting_balance = "100000"', 'simulated_starting_balance = "NaN"'),
        ('simulated_starting_balance = "100000"', 'simulated_starting_balance = "-1"'),
        ('simulated_starting_balance = "100000"', 'simulated_starting_balance = "1e1000"'),
        ('simulated_starting_balance = "100000"', 'simulated_starting_balance = "not-a-number"'),
        ('queue_model = "conservative"', 'queue_model = "live"'),
        ('queue_model = "conservative"', "queue_model = true"),
        ('fee_per_order = "0.01"', 'fee_per_order = "-1"'),
        ('fee_per_order = "0.01"', 'fee_per_order = "Infinity"'),
        ('fee_per_order = "0.01"', 'fee_per_order = "${SUSQ_API_KEY}"'),
        ("horizons_ms = [1000, 5000, 30000, 300000, 3600000]", "horizons_ms = [1000, true]"),
        ("horizons_ms = [1000, 5000, 30000, 300000, 3600000]", "horizons_ms = [1000, 1000]"),
        ("horizons_ms = [1000, 5000, 30000, 300000, 3600000]", "horizons_ms = []"),
        ("horizons_ms = [1000, 5000, 30000, 300000, 3600000]", "horizons_ms = 1000"),
        ("maximum_delay_ms = 1000", "maximum_delay_ms = true"),
        ("maximum_age_ms = 5000", "maximum_age_ms = 0"),
        ("maximum_age_ms = 5000", 'maximum_age_ms = "5000"'),
    ],
)
def test_malformed_public_policy_fails_without_echo(
    repo_root: Path, tmp_path: Path, before: str, after: str
) -> None:
    original = (repo_root / "config/research.toml").read_text()
    assert before in original
    policy = tmp_path / "policy.toml"
    policy.write_text(original.replace(before, after))
    with pytest.raises(ConfigurationError) as error:
        load_research_config(policy)
    assert "do-not-echo-secret" not in str(error.value)
    assert "SUSQ_API_KEY" not in str(error.value)


@pytest.mark.parametrize("payload", [b"not TOML", b"\xff", b"#" * 65537])
def test_bounded_input_and_bad_encoding(tmp_path: Path, payload: bytes) -> None:
    policy = tmp_path / "policy.toml"
    policy.write_bytes(payload)
    with pytest.raises(ConfigurationError):
        load_research_config(policy)


def test_absent_policy_and_invalid_typed_inputs(repo_root: Path, tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        load_research_config(tmp_path / "absent")
    config = load_research_config(repo_root / "config/research.toml")
    for field, value in (
        ("simulated_starting_balance", Decimal("NaN")),
        ("costs", None),
        ("queue_model", "conservative"),
        ("measurement", None),
    ):
        with pytest.raises(ConfigurationError):
            replace(config, **{field: value})  # type: ignore[arg-type]
