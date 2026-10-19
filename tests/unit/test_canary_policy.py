from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.execution.cash_admission import CashAdmissionLimits
from susqali.operations.canary_config import CanaryPolicy, load_canary_policy
from susqali.operations.config import ConfigurationError


def test_user_selected_caps_are_immutable_and_do_not_grant_send_authority() -> None:
    policy = load_canary_policy()
    assert policy.cash == CashAdmissionLimits(Decimal(100), Decimal(1000), Decimal(99000), 1, True)
    summary = policy.public_summary()
    assert summary["maximum_outstanding_orders"] == 1
    assert summary["allow_position_netting"] is False
    assert summary["order_submission_available"] is False
    assert policy.configuration_hash == load_canary_policy().configuration_hash
    with pytest.raises(FrozenInstanceError):
        policy.cash = CashAdmissionLimits(Decimal(1), Decimal(1), Decimal(99999))  # type: ignore[misc]


@pytest.mark.parametrize(
    "field,value",
    [
        ("maximum_order_notional", "101"),
        ("maximum_order_notional", "0"),
        ("maximum_order_notional", "-1"),
        ("maximum_order_notional", "NaN"),
        ("maximum_gross_exposure", "1001"),
        ("maximum_gross_exposure", "99"),
        ("minimum_cash", "98999"),
        ("minimum_cash", "Infinity"),
    ],
)
def test_policy_cannot_increase_authorized_spending(field: str, value: str) -> None:
    with pytest.raises(ValueError):
        changes: dict[str, Any] = {field: Decimal(value)}
        CanaryPolicy(replace(load_canary_policy().cash, **changes))


@pytest.mark.parametrize(
    "old,new",
    [
        ("schema_version = 1", "schema_version = true"),
        ('tournament_slug = "midterm-elections"', 'tournament_slug = "other"'),
        ("maximum_outstanding_orders = 1", "maximum_outstanding_orders = true"),
        ("maximum_outstanding_orders = 1", "maximum_outstanding_orders = 2"),
        ("buy_only = false", "buy_only = 1"),
        ("limit_orders_only = true", "limit_orders_only = false"),
        ("allow_position_netting = false", "allow_position_netting = true"),
        ('maximum_order_notional = "100"', "maximum_order_notional = 100"),
        ('maximum_gross_exposure = "1000"', 'maximum_gross_exposure = "NaN"'),
        ('minimum_cash = "99000"', 'minimum_cash = "bad-private-value"'),
    ],
)
def test_file_scope_and_amounts_fail_closed(tmp_path: Path, old: str, new: str) -> None:
    path = tmp_path / "canary.toml"
    path.write_text(Path("config/canary.toml").read_text().replace(old, new))
    with pytest.raises(ConfigurationError) as caught:
        load_canary_policy(path)
    assert "private" not in str(caught.value)


def test_lower_limits_are_allowed_but_unknown_fields_are_not(tmp_path: Path) -> None:
    policy = CanaryPolicy(CashAdmissionLimits(Decimal(10), Decimal(100), Decimal(99900), 1))
    assert policy.configuration_hash != load_canary_policy().configuration_hash
    path = tmp_path / "canary.toml"
    path.write_text(
        Path("config/canary.toml").read_text() + "\norder_submission_available = true\n"
    )
    with pytest.raises(ConfigurationError):
        load_canary_policy(path)
