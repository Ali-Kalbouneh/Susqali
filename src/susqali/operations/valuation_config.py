"""Typed public research valuation parameters, without execution authority."""

import json
from dataclasses import asdict, dataclass
from decimal import Decimal

from susqali.domain.values import Venue
from susqali.operations.config import ConfigurationError, _decimal, _table
from susqali.strategy.timing import TimingPolicy
from susqali.valuation.edge import EdgeConfig, UncertaintyConfig
from susqali.valuation.reference import ReferenceBlendConfig


@dataclass(frozen=True, slots=True)
class ValuationPolicy:
    reference: ReferenceBlendConfig
    uncertainty: UncertaintyConfig
    edge: EdgeConfig
    timing: TimingPolicy

    def __post_init__(self) -> None:
        if not (
            isinstance(self.reference, ReferenceBlendConfig)
            and isinstance(self.uncertainty, UncertaintyConfig)
            and isinstance(self.edge, EdgeConfig)
            and isinstance(self.timing, TimingPolicy)
        ):
            raise ConfigurationError("Invalid typed valuation policy")
        if self.edge.per_contract_cost != 0:
            raise ConfigurationError("Capture costs must derive from the research cost model")

    @classmethod
    def legacy(cls) -> "ValuationPolicy":
        """Explicit migration defaults for schema-1 research artifacts."""
        return cls(
            ReferenceBlendConfig(
                5000,
                2500,
                Decimal("0.0001"),
                ((Venue.KALSHI, Decimal(1)), (Venue.POLYMARKET, Decimal(1))),
                50,
            ),
            UncertaintyConfig(5000, Decimal(1), Decimal(1), Decimal(1), Decimal(1), Decimal(1), 50),
            EdgeConfig(5000, Decimal(0), Decimal(1), Decimal(1), 50),
            TimingPolicy(Decimal(1), 1, 0, 0),
        )

    def public_summary(self) -> dict[str, object]:
        def exact(value: object) -> str:
            if not isinstance(value, Decimal):
                raise TypeError("Unexpected policy field")
            return str(value)

        summary: dict[str, object] = json.loads(json.dumps(asdict(self), default=exact))
        summary.update(
            estimator="uncalibrated_reference_blend",
            cost_source="research_cost_model",
            authority="research",
            order_submission_available=False,
        )
        return summary


def parse_valuation_policy(value: object) -> ValuationPolicy:
    """Reject unknown authority fields and inexact TOML financial numbers."""
    raw = _table(value, {"reference", "uncertainty", "edge", "timing"})
    reference = _table(
        raw["reference"],
        {
            "maximum_age_ms",
            "age_decay_tau_ms",
            "sigma_epsilon",
            "kalshi_reliability",
            "polymarket_reliability",
            "decimal_precision",
        },
    )
    uncertainty = _table(
        raw["uncertainty"],
        {
            "maximum_age_ms",
            "floor",
            "spread_scale",
            "disagreement_scale",
            "staleness_scale",
            "maximum",
            "decimal_precision",
        },
    )
    edge = _table(
        raw["edge"], {"maximum_age_ms", "uncertainty_aversion", "minimum_edge", "decimal_precision"}
    )
    timing = _table(
        raw["timing"],
        {
            "minimum_edge",
            "minimum_distinct_snapshots",
            "minimum_persistence_seconds",
            "debounce_seconds",
        },
    )

    def integer(table: dict[str, object], key: str) -> int:
        value = table[key]
        if type(value) is not int:
            raise ConfigurationError("Invalid valuation integer")
        return value

    return ValuationPolicy(
        ReferenceBlendConfig(
            integer(reference, "maximum_age_ms"),
            integer(reference, "age_decay_tau_ms"),
            _decimal(reference["sigma_epsilon"]),
            (
                (Venue.KALSHI, _decimal(reference["kalshi_reliability"])),
                (Venue.POLYMARKET, _decimal(reference["polymarket_reliability"])),
            ),
            integer(reference, "decimal_precision"),
        ),
        UncertaintyConfig(
            integer(uncertainty, "maximum_age_ms"),
            _decimal(uncertainty["floor"]),
            _decimal(uncertainty["spread_scale"]),
            _decimal(uncertainty["disagreement_scale"]),
            _decimal(uncertainty["staleness_scale"]),
            _decimal(uncertainty["maximum"]),
            integer(uncertainty, "decimal_precision"),
        ),
        EdgeConfig(
            integer(edge, "maximum_age_ms"),
            Decimal(0),
            _decimal(edge["uncertainty_aversion"]),
            _decimal(edge["minimum_edge"]),
            integer(edge, "decimal_precision"),
        ),
        TimingPolicy(
            _decimal(timing["minimum_edge"]),
            integer(timing, "minimum_distinct_snapshots"),
            integer(timing, "minimum_persistence_seconds"),
            integer(timing, "debounce_seconds"),
        ),
    )
