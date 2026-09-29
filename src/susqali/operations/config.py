"""Strict, immutable public configuration. Secrets are never loaded here."""

import hashlib
import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path


class ConfigurationError(ValueError):
    """Invalid configuration; messages deliberately omit supplied values."""


class Mode(StrEnum):
    RESEARCH = "research"
    BACKTEST = "backtest"
    REPLAY = "replay"
    SHADOW = "shadow"
    HALTED = "halted"
    CANARY = "canary"
    LIVE = "live"


@dataclass(frozen=True, slots=True)
class RiskConfig:
    maximum_order_notional: Decimal = Decimal("0")
    maximum_gross_exposure: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        for value in (self.maximum_order_notional, self.maximum_gross_exposure):
            if not isinstance(value, Decimal) or not value.is_finite() or value != 0:
                raise ConfigurationError("Phase 0 requires finite, decimal, zero exposure caps")


@dataclass(frozen=True, slots=True)
class AppConfig:
    mode: Mode = Mode.RESEARCH
    maximum_reference_age_ms: int = 5000
    log_level: str = "INFO"
    risk: RiskConfig = field(default_factory=RiskConfig)

    def __post_init__(self) -> None:
        if not isinstance(self.mode, Mode) or self.mode in (Mode.CANARY, Mode.LIVE):
            raise ConfigurationError("Phase 0 supports only research and non-trading modes")
        if type(self.maximum_reference_age_ms) is not int or self.maximum_reference_age_ms <= 0:
            raise ConfigurationError("Reference age must be a positive integer")
        if self.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ConfigurationError("Unsupported log level")
        if not isinstance(self.risk, RiskConfig):
            raise ConfigurationError("Risk configuration has the wrong type")

    def public_summary(self) -> dict[str, object]:
        """An explicit allow-list: environment variables and paths never enter output."""
        return {
            "schema_version": 1,
            "mode": self.mode.value,
            "maximum_reference_age_ms": self.maximum_reference_age_ms,
            "log_level": self.log_level,
            "risk": {
                "maximum_order_notional": "0",
                "maximum_gross_exposure": "0",
            },
            "order_submission_available": False,
        }

    @property
    def config_hash(self) -> str:
        payload = json.dumps(self.public_summary(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()


def _table(value: object, expected: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != expected:
        raise ConfigurationError("Configuration contains missing or unsupported fields")
    return {str(key): item for key, item in value.items()}


def _read(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except (OSError, ValueError):
        raise ConfigurationError("Cannot read a valid TOML configuration") from None


def _decimal(value: object) -> Decimal:
    if not isinstance(value, str) or len(value) > 64:
        raise ConfigurationError("Risk amounts must be quoted decimal strings")
    try:
        return Decimal(value)
    except InvalidOperation:
        raise ConfigurationError("Invalid risk amount") from None


def load_config(
    defaults: Path, risk_path: Path, *, environ: Mapping[str, str] | None = None
) -> AppConfig:
    """Load public TOML and the sole supported environment override, BOT_MODE.

    No implicit .env reads, credential reads, or environment interpolation occur.
    Unknown public config fields are rejected, not logged or silently accepted.
    """
    raw = _table(_read(defaults), {"schema_version", "mode", "data", "logging"})
    risk = _table(
        _read(risk_path),
        {"schema_version", "maximum_order_notional", "maximum_gross_exposure"},
    )
    if any(type(v) is not int or v != 1 for v in (raw["schema_version"], risk["schema_version"])):
        raise ConfigurationError("Unsupported configuration schema version")
    data = _table(raw["data"], {"maximum_reference_age_ms"})
    logging = _table(raw["logging"], {"level"})
    mode = (environ or {}).get("BOT_MODE", raw["mode"])
    try:
        selected_mode = Mode(mode) if isinstance(mode, str) else None
    except ValueError:
        raise ConfigurationError("Unsupported operating mode") from None
    age, level = data["maximum_reference_age_ms"], logging["level"]
    if selected_mode is None or type(age) is not int or not isinstance(level, str):
        raise ConfigurationError("Invalid configuration field types")
    return AppConfig(
        mode=selected_mode,
        maximum_reference_age_ms=age,
        log_level=level,
        risk=RiskConfig(
            _decimal(risk["maximum_order_notional"]), _decimal(risk["maximum_gross_exposure"])
        ),
    )
