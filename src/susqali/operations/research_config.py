"""Public offline simulation inputs; never credentials or live exposure limits."""

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path

from susqali.operations.config import ConfigurationError, _decimal, _table
from susqali.operations.valuation_config import ValuationPolicy, parse_valuation_policy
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
    valuation: ValuationPolicy = field(default_factory=ValuationPolicy.legacy)

    def __post_init__(self) -> None:
        if (
            not _amount(self.simulated_starting_balance)
            or not isinstance(self.costs, ExecutionCostModel)
            or not isinstance(self.queue_model, QueueModel)
            or not isinstance(self.measurement, MeasurementPolicy)
            or not isinstance(self.valuation, ValuationPolicy)
        ):
            raise ConfigurationError("Invalid typed offline research configuration")

    def public_summary(self) -> dict[str, object]:
        return {
            "schema_version": 2,
            "authority": "research",
            "simulated_starting_balance": str(self.simulated_starting_balance),
            "costs": {name: str(value) for name, value in asdict(self.costs).items()},
            "queue_model": self.queue_model.value,
            "measurement": {
                **asdict(self.measurement),
                "horizons_ms": list(self.measurement.horizons_ms),
            },
            "valuation": self.valuation.public_summary(),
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
        document = tomllib.loads(payload.decode("utf-8"))
        schema = document.get("schema_version")
        if type(schema) is not int or schema not in (1, 2):
            raise ConfigurationError("Unsupported research configuration schema")
        fields = {
            "schema_version",
            "simulated_starting_balance",
            "queue_model",
            "costs",
            "measurement",
        }
        raw = _table(document, fields | ({"valuation"} if schema == 2 else set()))
        valuation = (
            parse_valuation_policy(raw["valuation"]) if schema == 2 else ValuationPolicy.legacy()
        )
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
            valuation,
        )
    except (OSError, ValueError):
        raise ConfigurationError("Cannot read a valid public research configuration") from None


def research_config_from_snapshot(value: object) -> ResearchConfig:
    """Restore only a complete research policy; reject authority and hidden fields."""
    try:
        raw = _table(
            value,
            {
                "schema_version",
                "authority",
                "simulated_starting_balance",
                "costs",
                "queue_model",
                "measurement",
                "valuation",
                "order_submission_available",
                "promotion_available",
            },
        )
        if (
            type(raw["schema_version"]) is not int
            or raw["schema_version"] != 2
            or raw["authority"] != "research"
            or raw["order_submission_available"] is not False
            or raw["promotion_available"] is not False
        ):
            raise ConfigurationError("Invalid research snapshot authority")
        valuation = _table(
            raw["valuation"],
            {
                "reference",
                "uncertainty",
                "edge",
                "timing",
                "estimator",
                "cost_source",
                "authority",
                "order_submission_available",
            },
        )
        if (
            valuation["estimator"] != "uncalibrated_reference_blend"
            or valuation["cost_source"] != "research_cost_model"
            or valuation["authority"] != "research"
            or valuation["order_submission_available"] is not False
        ):
            raise ConfigurationError("Invalid valuation snapshot authority")
        reference = _table(
            valuation["reference"],
            {
                "maximum_age_ms",
                "age_decay_tau_ms",
                "sigma_epsilon",
                "venue_reliability",
                "decimal_precision",
            },
        )
        reliability = reference.pop("venue_reliability")
        if (
            not isinstance(reliability, list)
            or len(reliability) != 2
            or any(not isinstance(item, list) or len(item) != 2 for item in reliability)
            or reliability[0][0] != "kalshi"
            or reliability[1][0] != "polymarket"
        ):
            raise ConfigurationError("Invalid reference reliability snapshot")
        reference.update(
            kalshi_reliability=reliability[0][1], polymarket_reliability=reliability[1][1]
        )
        edge = _table(
            valuation["edge"],
            {
                "maximum_age_ms",
                "per_contract_cost",
                "uncertainty_aversion",
                "minimum_edge",
                "decimal_precision",
            },
        )
        if _decimal(edge.pop("per_contract_cost")) != 0:
            raise ConfigurationError("Invalid snapshot cost source")
        policy = parse_valuation_policy(
            {
                "reference": reference,
                "uncertainty": valuation["uncertainty"],
                "edge": edge,
                "timing": valuation["timing"],
            }
        )
        costs = _table(raw["costs"], {"fee_per_order", "fee_per_share", "settlement_fee_per_share"})
        measurement = _table(
            raw["measurement"], {"horizons_ms", "maximum_delay_ms", "maximum_age_ms"}
        )
        horizons = measurement["horizons_ms"]
        delay, age = measurement["maximum_delay_ms"], measurement["maximum_age_ms"]
        if (
            not isinstance(horizons, list)
            or any(type(item) is not int for item in horizons)
            or type(delay) is not int
            or type(age) is not int
            or not isinstance(raw["queue_model"], str)
        ):
            raise ConfigurationError("Invalid snapshot measurement types")
        return ResearchConfig(
            _decimal(raw["simulated_starting_balance"]),
            ExecutionCostModel(
                *(
                    _decimal(costs[k])
                    for k in ("fee_per_order", "fee_per_share", "settlement_fee_per_share")
                )
            ),
            QueueModel(raw["queue_model"]),
            MeasurementPolicy(tuple(horizons), delay, age),
            policy,
        )
    except (ValueError, TypeError, KeyError, IndexError):
        raise ConfigurationError("Cannot restore a valid research policy snapshot") from None
