"""Public offline simulation inputs; never credentials or live exposure limits."""

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from susqali.operations.config import ConfigurationError, _decimal, _table
from susqali.research.replay import MeasurementPolicy
from susqali.risk.engine import _amount
from susqali.simulation.bot import ExecutionCostModel
from susqali.simulation.fills import QueueModel


@dataclass(frozen=True, slots=True)
class ResearchConfig:
    simulated_starting_balance: Decimal
    costs: ExecutionCostModel
    queue_model: QueueModel
    measurement: MeasurementPolicy

    def __post_init__(self) -> None:
        if (
            not _amount(self.simulated_starting_balance)
            or not isinstance(self.costs, ExecutionCostModel)
            or not isinstance(self.queue_model, QueueModel)
            or not isinstance(self.measurement, MeasurementPolicy)
        ):
            raise ConfigurationError("Invalid typed offline research configuration")

    def public_summary(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "authority": "research",
            "simulated_starting_balance": str(self.simulated_starting_balance),
            "costs": {name: str(value) for name, value in asdict(self.costs).items()},
            "queue_model": self.queue_model.value,
            "measurement": asdict(self.measurement),
            "order_submission_available": False,
            "promotion_available": False,
        }

    @property
    def config_hash(self) -> str:
        payload = json.dumps(self.public_summary(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()


def load_research_config(path: Path) -> ResearchConfig:
    """Strict bounded TOML. No environment interpolation or implicit .env loading."""
    try:
        with path.open("rb") as source:
            payload = source.read(65537)
        if len(payload) > 65536:
            raise ConfigurationError("Research configuration exceeds its size bound")
        raw = _table(
            tomllib.loads(payload.decode("utf-8")),
            {"schema_version", "simulated_starting_balance", "queue_model", "costs", "measurement"},
        )
        if type(raw["schema_version"]) is not int or raw["schema_version"] != 1:
            raise ConfigurationError("Unsupported research configuration schema")
        costs = _table(raw["costs"], {"fee_per_order", "fee_per_share", "settlement_fee_per_share"})
        measurement = _table(
            raw["measurement"], {"horizons_ms", "maximum_delay_ms", "maximum_age_ms"}
        )
        horizons = measurement["horizons_ms"]
        delay, age = measurement["maximum_delay_ms"], measurement["maximum_age_ms"]
        queue = raw["queue_model"]
        if (
            not isinstance(horizons, list)
            or any(type(item) is not int for item in horizons)
            or type(delay) is not int
            or type(age) is not int
            or not isinstance(queue, str)
        ):
            raise ConfigurationError("Invalid research configuration field types")
        return ResearchConfig(
            _decimal(raw["simulated_starting_balance"]),
            ExecutionCostModel(
                _decimal(costs["fee_per_order"]),
                _decimal(costs["fee_per_share"]),
                _decimal(costs["settlement_fee_per_share"]),
            ),
            QueueModel(queue),
            MeasurementPolicy(tuple(horizons), delay, age),
        )
    except (OSError, ValueError):
        raise ConfigurationError("Cannot read a valid public research configuration") from None
