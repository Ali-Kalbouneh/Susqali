from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, cast

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Quantity
from susqali.risk.engine import (
    MarketExposure,
    OrderRiskRequest,
    RiskAction,
    RiskDecision,
    RiskError,
    RiskLimitName,
    RiskLimits,
    RiskSnapshot,
    assess_order,
)

MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
OTHER = replace(MARKET, district="03")


def limits(
    *,
    order: str = "100",
    contract: str = "200",
    reserve: str = "10",
) -> RiskLimits:
    return RiskLimits(Decimal(order), Decimal(contract), Decimal(reserve))


def request(
    *, price: str = "0.50", quantity: int = 100, market: MarketKey = MARKET
) -> OrderRiskRequest:
    return OrderRiskRequest(
        Identifier("risk:req-1"), market, Price.from_string(price), Quantity(quantity)
    )


def test_order_worst_case_cost_is_exact_and_limits_are_inclusive() -> None:
    proposal = request(price="0.375", quantity=100)
    assert proposal.worst_case_loss == Decimal("37.500000")
    snapshot = RiskSnapshot(Decimal("100"), (MarketExposure(MARKET, Decimal("62.5")),))
    result = assess_order(
        proposal,
        snapshot,
        limits(order="37.5", contract="100", reserve="62.5"),
    )
    assert result.action is RiskAction.APPROVE
    assert result.binding_limits == ()
    assert result.contract_exposure_before == Decimal("62.5")
    assert result.contract_exposure_after == Decimal("100.000000")
    assert result.free_balance_before == Decimal(100)
    assert result.free_balance_after == Decimal("62.500000")


def test_order_and_contract_caps_reject_without_mutating_snapshot() -> None:
    snapshot = RiskSnapshot(Decimal(100), (MarketExposure(MARKET, Decimal(80)),))
    result = assess_order(
        request(price="0.50", quantity=50), snapshot, limits(order="20", contract="100")
    )
    assert result.action is RiskAction.REJECT
    assert result.binding_limits == (RiskLimitName.ORDER_NOTIONAL, RiskLimitName.CONTRACT_EXPOSURE)
    assert result.free_balance_after == result.free_balance_before
    assert result.contract_exposure_after == result.contract_exposure_before
    assert snapshot.contract_exposures[0].worst_case_loss == Decimal(80)


def test_free_balance_reserve_boundary_and_multiple_limit_reporting() -> None:
    proposal = request(price="0.25", quantity=100)
    allowed = assess_order(
        proposal, RiskSnapshot(Decimal(50)), limits(order="25", contract="25", reserve="25")
    )
    assert allowed.action is RiskAction.APPROVE
    too_low = assess_order(
        proposal, RiskSnapshot(Decimal("49.99")), limits(order="25", contract="25", reserve="25")
    )
    assert too_low.action is RiskAction.REJECT
    assert too_low.binding_limits == (RiskLimitName.FREE_BALANCE,)
    all_three = assess_order(
        proposal,
        RiskSnapshot(Decimal(10), (MarketExposure(MARKET, Decimal(20)),)),
        limits(order="20", contract="40", reserve="5"),
    )
    assert all_three.binding_limits == (
        RiskLimitName.ORDER_NOTIONAL,
        RiskLimitName.CONTRACT_EXPOSURE,
        RiskLimitName.FREE_BALANCE,
    )


def test_different_market_exposure_does_not_consume_this_contract_cap() -> None:
    snapshot = RiskSnapshot(Decimal(100), (MarketExposure(OTHER, Decimal(1000)),))
    result = assess_order(
        request(price="0.10", quantity=10), snapshot, limits(order="1", contract="1")
    )
    assert result.action is RiskAction.APPROVE
    assert result.contract_exposure_before == 0
    assert result.contract_exposure_after == Decimal("1.000000")


@pytest.mark.parametrize(
    "changes",
    [
        {"maximum_order_notional": Decimal(-1)},
        {"maximum_contract_notional": Decimal("NaN")},
        {"minimum_free_balance": 1.0},
        {"minimum_free_balance": Decimal("1E-25")},
    ],
)
def test_risk_limits_reject_invalid_or_unsupported_numbers(changes: dict[str, object]) -> None:
    with pytest.raises(RiskError):
        replace(limits(), **cast(Any, changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"market": "bad"},
        {"worst_case_loss": Decimal(-1)},
        {"worst_case_loss": Decimal("Infinity")},
    ],
)
def test_market_exposure_rejects_invalid_values(changes: dict[str, object]) -> None:
    with pytest.raises(RiskError):
        replace(MarketExposure(MARKET, Decimal(0)), **cast(Any, changes))


def test_snapshot_rejects_invalid_balance_types_and_duplicate_contracts() -> None:
    with pytest.raises(RiskError, match="Free balance"):
        RiskSnapshot(1.0)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="typed records"):
        RiskSnapshot(Decimal(1), (cast(Any, "bad"),))
    exposure = MarketExposure(MARKET, Decimal(1))
    with pytest.raises(RiskError, match="one exposure"):
        RiskSnapshot(Decimal(10), (exposure, exposure))


@pytest.mark.parametrize(
    "changes",
    [
        {"request_id": "bad"},
        {"market": "bad"},
        {"limit_price": Decimal("0.5")},
        {"quantity": 100},
        {"quantity": Quantity(0)},
    ],
)
def test_risk_request_requires_canonical_positive_fields(changes: dict[str, object]) -> None:
    with pytest.raises(RiskError):
        replace(request(), **cast(Any, changes))


def test_assessor_rejects_untyped_inputs_and_risk_decision_invariants() -> None:
    valid_request, valid_snapshot, valid_limits = request(), RiskSnapshot(Decimal(10)), limits()
    with pytest.raises(RiskError, match="typed order-risk"):
        assess_order(None, valid_snapshot, valid_limits)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="typed risk snapshot"):
        assess_order(valid_request, None, valid_limits)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="typed risk snapshot"):
        assess_order(valid_request, valid_snapshot, None)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="typed"):
        RiskDecision(
            "bad",  # type: ignore[arg-type]
            RiskAction.APPROVE,
            (),
            Decimal(1),
            Decimal(0),
            Decimal(1),
            Decimal(10),
            Decimal(9),
        )
    with pytest.raises(RiskError, match="Approved decisions"):
        RiskDecision(
            Identifier("risk:r"),
            RiskAction.APPROVE,
            (RiskLimitName.ORDER_NOTIONAL,),
            Decimal(1),
            Decimal(0),
            Decimal(1),
            Decimal(10),
            Decimal(9),
        )
    with pytest.raises(RiskError, match="Rejected decisions"):
        RiskDecision(
            Identifier("risk:r"),
            RiskAction.REJECT,
            (),
            Decimal(1),
            Decimal(0),
            Decimal(0),
            Decimal(10),
            Decimal(10),
        )
    with pytest.raises(RiskError, match="finite, nonnegative"):
        RiskDecision(
            Identifier("risk:r"),
            RiskAction.REJECT,
            (RiskLimitName.ORDER_NOTIONAL,),
            Decimal(-1),
            Decimal(0),
            Decimal(0),
            Decimal(10),
            Decimal(10),
        )
    with pytest.raises(RiskError, match="typed names"):
        RiskDecision(
            Identifier("risk:r"),
            RiskAction.REJECT,
            (cast(Any, "bad"),),
            Decimal(1),
            Decimal(0),
            Decimal(0),
            Decimal(10),
            Decimal(10),
        )


@pytest.mark.parametrize("container", [list, iter])
def test_snapshot_rejects_mutable_or_single_use_exposures(container: Any) -> None:
    exposure = MarketExposure(MARKET, Decimal(100))
    with pytest.raises(RiskError, match="immutable tuple"):
        RiskSnapshot(Decimal(100), container((exposure,)))


def test_decision_rejects_mutable_binding_limits() -> None:
    result = assess_order(request(), RiskSnapshot(Decimal(100)), limits())
    with pytest.raises(RiskError, match="immutable tuple"):
        replace(result, binding_limits=cast(Any, []))


def test_valid_exposure_carry_preserves_all_37_digits() -> None:
    snapshot = RiskSnapshot(
        Decimal(100),
        (MarketExposure(MARKET, Decimal("999999999999999999.999999999999999999")),),
    )
    result = assess_order(request(quantity=1), snapshot, limits(contract="2000000000000000000"))
    assert result.action is RiskAction.APPROVE
    assert result.contract_exposure_after == Decimal("1000000000000000000.499999999999999999")
    assert result.free_balance_after == Decimal("99.5")


def test_exposure_carry_beyond_supported_limit_rejects_normally() -> None:
    snapshot = RiskSnapshot(
        Decimal(100),
        (MarketExposure(MARKET, Decimal("9999999999999999999.999999999999999999")),),
    )
    result = assess_order(
        request(quantity=1), snapshot, limits(contract="9999999999999999999.999999999999999999")
    )
    assert result.action is RiskAction.REJECT
    assert result.binding_limits == (RiskLimitName.CONTRACT_EXPOSURE,)
    assert result.contract_exposure_after == snapshot.contract_exposures[0].worst_case_loss


def test_risk_arithmetic_does_not_inherit_caller_decimal_context() -> None:
    from decimal import Inexact, localcontext

    proposal, snapshot, caps = request(), RiskSnapshot(Decimal(100)), limits()
    expected = assess_order(proposal, snapshot, caps)
    with localcontext() as context:
        context.prec = 1
        context.Emax = 1
        context.Emin = -1
        context.traps[Inexact] = True
        assert assess_order(proposal, snapshot, caps) == expected


@given(
    ticks=st.integers(min_value=0, max_value=1_000_000),
    units=st.integers(min_value=1, max_value=2**63 - 1),
    existing_units=st.integers(min_value=0, max_value=10**37 - 1),
    balance_units=st.integers(min_value=0, max_value=10**37 - 1),
)
def test_risk_boundaries_match_exact_integer_arithmetic(
    ticks: int, units: int, existing_units: int, balance_units: int
) -> None:
    def amount(value: int) -> Decimal:
        whole, fraction = divmod(value, 10**18)
        return Decimal(f"{whole}.{fraction:018d}")

    maximum = 10**37 - 1
    snapshot = RiskSnapshot(
        amount(balance_units), (MarketExposure(MARKET, amount(existing_units)),)
    )
    proposal = OrderRiskRequest(Identifier("risk:property"), MARKET, Price(ticks), Quantity(units))
    caps = RiskLimits(amount(maximum), amount(maximum), Decimal(0))
    result = assess_order(proposal, snapshot, caps)
    cost_units = ticks * units * 10**12
    expected_approval = existing_units + cost_units <= maximum and cost_units <= balance_units
    assert (result.action is RiskAction.APPROVE) == expected_approval
    if expected_approval:
        assert result.contract_exposure_after == amount(existing_units + cost_units)
        assert result.free_balance_after == amount(balance_units - cost_units)
    else:
        assert result.contract_exposure_after == amount(existing_units)
        assert result.free_balance_after == amount(balance_units)
