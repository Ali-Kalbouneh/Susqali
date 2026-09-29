import json
from dataclasses import FrozenInstanceError
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.operations.config import (
    AppConfig,
    ConfigurationError,
    Mode,
    RiskConfig,
    load_config,
)
from susqali.operations.redaction import REDACTED, redact


def test_defaults_are_immutable_and_hashable(repo_root: Path) -> None:
    config = load_config(repo_root / "config/defaults.toml", repo_root / "config/risk.toml")
    assert config == AppConfig()
    assert config.mode == Mode.RESEARCH
    assert config.public_summary()["order_submission_available"] is False
    assert len(config.config_hash) == 64
    with pytest.raises(FrozenInstanceError):
        config.mode = Mode.LIVE  # type: ignore[misc]


@pytest.mark.parametrize("mode", [Mode.CANARY, Mode.LIVE, "research", None])
def test_constructor_blocks_unsafe_or_untyped_modes(mode: object) -> None:
    with pytest.raises(ConfigurationError):
        AppConfig(mode=mode)  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", ["live", "canary", "LIVE", "", "unknown"])
def test_environment_cannot_enable_orders(repo_root: Path, mode: str) -> None:
    with pytest.raises(ConfigurationError):
        load_config(
            repo_root / "config/defaults.toml",
            repo_root / "config/risk.toml",
            environ={"BOT_MODE": mode},
        )


def test_configuration_hash_tracks_public_inputs_only(repo_root: Path) -> None:
    a = load_config(repo_root / "config/defaults.toml", repo_root / "config/risk.toml")
    b = load_config(
        repo_root / "config/defaults.toml",
        repo_root / "config/risk.toml",
        environ={"SUSQ_API_KEY": "test-fixture-secret", "UNRELATED": "different"},
    )
    assert a.config_hash == b.config_hash
    assert "test-fixture-secret" not in json.dumps(b.public_summary())
    assert AppConfig(mode=Mode.REPLAY).config_hash != a.config_hash
    assert AppConfig(maximum_reference_age_ms=1).config_hash != a.config_hash


@given(st.integers(max_value=0))
def test_nonpositive_age_is_rejected(age: int) -> None:
    with pytest.raises(ConfigurationError):
        AppConfig(maximum_reference_age_ms=age)


@pytest.mark.parametrize(
    "amount",
    [
        Decimal("1"),
        Decimal("-1"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("sNaN"),
        0.0,
        0,
        "0",
    ],
)
def test_exposure_caps_fail_closed(amount: object) -> None:
    with pytest.raises(ConfigurationError):
        RiskConfig(maximum_order_notional=amount)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"maximum_reference_age_ms": True},
        {"maximum_reference_age_ms": 1.0},
        {"log_level": "VERBOSE"},
        {"risk": None},
    ],
)
def test_constructor_type_boundaries(changes: dict[str, object]) -> None:
    with pytest.raises(ConfigurationError):
        AppConfig(**changes)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "replacement",
    [
        "schema_version = true",
        "schema_version = 2",
        'schema_version = 1\napi_key = "test-fixture-secret"',
    ],
)
def test_schema_and_unknown_fields_are_rejected(
    repo_root: Path,
    tmp_path: Path,
    replacement: str,
) -> None:
    raw = (repo_root / "config/defaults.toml").read_text()
    path = tmp_path / "bad.toml"
    path.write_text(raw.replace("schema_version = 1", replacement))
    with pytest.raises(ConfigurationError) as error:
        load_config(path, repo_root / "config/risk.toml")
    assert "test-fixture-secret" not in str(error.value)


@pytest.mark.parametrize(
    "before,after",
    [
        ('mode = "research"', "mode = 5"),
        ("maximum_reference_age_ms = 5000", "maximum_reference_age_ms = true"),
        ('level = "INFO"', "level = 3"),
        ("[data]", "[unknown]"),
        ('mode = "research"', 'mode = "unknown"'),
    ],
)
def test_invalid_toml_types(repo_root: Path, tmp_path: Path, before: str, after: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text((repo_root / "config/defaults.toml").read_text().replace(before, after))
    with pytest.raises(ConfigurationError):
        load_config(path, repo_root / "config/risk.toml")


@pytest.mark.parametrize(
    "amount", ["0.0", "true", '"nonsense"', '"NaN"', '"1"', '"' + "0" * 65 + '"']
)
def test_risk_toml_is_strict(repo_root: Path, tmp_path: Path, amount: str) -> None:
    path = tmp_path / "risk.toml"
    raw = (repo_root / "config/risk.toml").read_text()
    path.write_text(
        raw.replace('maximum_order_notional = "0"', f"maximum_order_notional = {amount}")
    )
    with pytest.raises(ConfigurationError):
        load_config(repo_root / "config/defaults.toml", path)


def test_missing_or_malformed_config(repo_root: Path, tmp_path: Path) -> None:
    path = tmp_path / "invalid.toml"
    with pytest.raises(ConfigurationError):
        load_config(path, repo_root / "config/risk.toml")
    path.write_text("[[this is not TOML")
    with pytest.raises(ConfigurationError):
        load_config(path, repo_root / "config/risk.toml")


def test_recursive_redaction_does_not_mutate_or_repr_secrets() -> None:
    class Dangerous:
        def __repr__(self) -> str:
            raise AssertionError("Secret-bearing objects must never be rendered")

    source = {
        "headers": {"Authorization": "test-secret", "Set-Cookie": "test-cookie"},
        "nested": [{"api-key": "test-key", "count": 2}],
        "ok": (True, None),
        "object": Dangerous(),
    }
    assert redact(source) == {
        "headers": {"Authorization": REDACTED, "Set-Cookie": REDACTED},
        "nested": [{"api-key": REDACTED, "count": 2}],
        "ok": [True, None],
        "object": "[UNSUPPORTED]",
    }
    assert source["headers"] == {"Authorization": "test-secret", "Set-Cookie": "test-cookie"}
