"""Immutable first-run spending limits; policy loading grants no send authority."""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from susqali.execution.cash_admission import CashAdmissionLimits
from susqali.operations.config import ConfigurationError, _decimal, _read, _table


@dataclass(frozen=True, slots=True)
class CanaryPolicy:
    cash: CashAdmissionLimits

    def __post_init__(self) -> None:
        if (
            not isinstance(self.cash, CashAdmissionLimits)
            or not Decimal(0) < self.cash.maximum_order_notional <= Decimal(100)
            or not self.cash.maximum_order_notional
            <= self.cash.maximum_gross_exposure
            <= Decimal(1000)
            or self.cash.minimum_cash < Decimal(99000)
            or self.cash.maximum_outstanding_orders != 1
        ):
            raise ConfigurationError("canary_policy_exceeds_user_limits")

    def public_summary(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "tournament_slug": "midterm-elections",
            "maximum_order_notional": str(self.cash.maximum_order_notional),
            "maximum_gross_exposure": str(self.cash.maximum_gross_exposure),
            "minimum_cash": str(self.cash.minimum_cash),
            "maximum_outstanding_orders": 1,
            "buy_only": not self.cash.allow_sales,
            "limit_orders_only": True,
            "allow_position_netting": False,
            "order_submission_available": False,
        }

    @property
    def configuration_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(self.public_summary(), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


def load_canary_policy(path: Path = Path("config/canary.toml")) -> CanaryPolicy:
    raw = _table(
        _read(path),
        {
            "schema_version",
            "tournament_slug",
            "maximum_order_notional",
            "maximum_gross_exposure",
            "minimum_cash",
            "maximum_outstanding_orders",
            "buy_only",
            "limit_orders_only",
            "allow_position_netting",
        },
    )
    if (
        type(raw["schema_version"]) is not int
        or raw["schema_version"] != 1
        or raw["tournament_slug"] != "midterm-elections"
        or type(raw["maximum_outstanding_orders"]) is not int
        or raw["maximum_outstanding_orders"] != 1
        or type(raw["buy_only"]) is not bool
        or raw["limit_orders_only"] is not True
        or raw["allow_position_netting"] is not False
    ):
        raise ConfigurationError("canary_policy_scope_invalid")
    try:
        return CanaryPolicy(
            CashAdmissionLimits(
                _decimal(raw["maximum_order_notional"]),
                _decimal(raw["maximum_gross_exposure"]),
                _decimal(raw["minimum_cash"]),
                maximum_outstanding_orders=1,
                allow_sales=not raw["buy_only"],
            )
        )
    except ValueError:
        raise ConfigurationError("canary_policy_amounts_invalid") from None
