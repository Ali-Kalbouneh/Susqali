from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Quantity
from susqali.risk.engine import RiskError
from susqali.risk.portfolio import (
    ContractSide,
    GroupKind,
    GroupMembership,
    JointOutcome,
    PortfolioAction,
    PortfolioDecision,
    PortfolioLimitName,
    PortfolioLimits,
    PortfolioPosition,
    PortfolioSnapshot,
    assess_portfolio,
)

RACE_A = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
RACE_B = replace(RACE_A, district="03")
RACE = Identifier("race:al-house")


def position(market: MarketKey, side: ContractSide, price: str, qty: int) -> PortfolioPosition:
    return PortfolioPosition(market, side, Price.from_string(price), Quantity(qty))


def limits(**overrides: object) -> PortfolioLimits:
    base: dict[str, object] = {
        "maximum_gross_exposure": Decimal(1000),
        "maximum_drawdown": Decimal(1000),
        "maximum_session_loss": Decimal(1000),
        "maximum_scenario_loss": Decimal(1000),
    }
    base.update(overrides)
    return PortfolioLimits(**base)  # type: ignore[arg-type]


def assess(
    snapshot: PortfolioSnapshot,
    *,
    memberships: tuple[GroupMembership, ...] = (),
    caps: PortfolioLimits | None = None,
    scenarios: tuple[JointOutcome, ...] = (),
    verified: bool = True,
) -> PortfolioDecision:
    return assess_portfolio(
        snapshot, memberships, caps or limits(), scenarios, outcome_space_verified=verified
    )


def test_race_group_exposure_counts_related_markets_and_caps_inclusive() -> None:
    snapshot = PortfolioSnapshot(
        (
            position(RACE_A, ContractSide.YES, "0.4", 100),
            position(RACE_B, ContractSide.NO, "0.3", 100),
        ),
        Decimal(100),
        Decimal(100),
        Decimal(0),
    )
    memberships = (
        GroupMembership(RACE_A, GroupKind.RACE, RACE),
        GroupMembership(RACE_B, GroupKind.RACE, RACE),
    )
    result = assess(
        snapshot,
        memberships=memberships,
        caps=limits(group_caps=((GroupKind.RACE, RACE, Decimal(70)),)),
        scenarios=(JointOutcome(Identifier("scenario:none"), frozenset()),),
    )
    assert result.action is PortfolioAction.APPROVE
    assert result.gross_exposure == Decimal(70)
    assert result.group_exposures == ((GroupKind.RACE, RACE, Decimal(70)),)


def test_exact_joint_outcomes_net_hedged_contracts_without_standalone_double_count() -> None:
    snapshot = PortfolioSnapshot(
        (
            position(RACE_A, ContractSide.YES, "0.6", 100),
            position(RACE_A, ContractSide.NO, "0.4", 100),
        ),
        Decimal(100),
        Decimal(100),
        Decimal(0),
    )
    scenarios = (
        JointOutcome(Identifier("scenario:yes"), frozenset({RACE_A})),
        JointOutcome(Identifier("scenario:no"), frozenset()),
    )
    result = assess(snapshot, scenarios=scenarios)
    assert result.worst_case_loss == 0
    assert tuple(item.loss for item in result.scenario_losses) == (Decimal(0), Decimal(0))


def test_joint_scenario_reports_actual_portfolio_downside() -> None:
    snapshot = PortfolioSnapshot(
        (position(RACE_A, ContractSide.YES, "0.7", 100),), Decimal(100), Decimal(100), Decimal(0)
    )
    scenarios = (JointOutcome(Identifier("scenario:no"), frozenset()),)
    result = assess(snapshot, scenarios=scenarios, caps=limits(maximum_scenario_loss=Decimal(69)))
    assert result.action is PortfolioAction.REJECT
    assert PortfolioLimitName.SCENARIO_LOSS in result.binding_limits
    assert result.worst_case_loss == Decimal(70)


def test_proposed_position_is_stress_tested_without_mutating_snapshot() -> None:
    snapshot = PortfolioSnapshot((), Decimal(100), Decimal(100), Decimal(0))
    proposal = position(RACE_A, ContractSide.YES, "0.7", 100)
    scenario = JointOutcome(Identifier("scenario:no"), frozenset())
    result = assess_portfolio(
        snapshot,
        (),
        limits(maximum_scenario_loss=Decimal(69)),
        (scenario,),
        outcome_space_verified=True,
        proposed_position=proposal,
    )
    assert result.worst_case_loss == Decimal(70)
    assert result.action is PortfolioAction.REJECT
    assert snapshot.positions == ()


def test_unverified_or_missing_scenarios_fail_closed() -> None:
    snapshot = PortfolioSnapshot((), Decimal(100), Decimal(100), Decimal(0))
    for scenarios, verified in (
        ((), True),
        ((JointOutcome(Identifier("scenario:a"), frozenset()),), False),
    ):
        result = assess(snapshot, scenarios=scenarios, verified=verified)
        assert result.action is PortfolioAction.REJECT
        assert PortfolioLimitName.SCENARIO_COVERAGE in result.binding_limits


@pytest.mark.parametrize(
    ("snapshot", "limits_value", "expected"),
    [
        (
            PortfolioSnapshot((), Decimal(80), Decimal(100), Decimal(0)),
            limits(maximum_drawdown=Decimal(19)),
            PortfolioLimitName.DRAWDOWN,
        ),
        (
            PortfolioSnapshot((), Decimal(100), Decimal(100), Decimal(11)),
            limits(maximum_session_loss=Decimal(10)),
            PortfolioLimitName.SESSION_LOSS,
        ),
        (
            PortfolioSnapshot((), Decimal(100), Decimal(100), Decimal(0), True),
            limits(),
            PortfolioLimitName.KILL_SWITCH,
        ),
        (
            PortfolioSnapshot(
                (position(RACE_A, ContractSide.YES, "0.5", 100),),
                Decimal(100),
                Decimal(100),
                Decimal(0),
            ),
            limits(maximum_gross_exposure=Decimal(49)),
            PortfolioLimitName.GROSS_EXPOSURE,
        ),
    ],
)
def test_portfolio_hard_controls(snapshot: Any, limits_value: Any, expected: Any) -> None:
    result = assess(
        snapshot,
        caps=limits_value,
        scenarios=(JointOutcome(Identifier("scenario:no"), frozenset()),),
    )
    assert result.action is PortfolioAction.REJECT
    assert expected in result.binding_limits


def test_invalid_snapshot_types_and_duplicate_scenario_ids_reject() -> None:
    with pytest.raises(RiskError, match="equity"):
        replace(
            PortfolioSnapshot((), Decimal(1), Decimal(1), Decimal(0)),
            equity=1.0,  # type: ignore[arg-type]
        )
    snapshot = PortfolioSnapshot((), Decimal(1), Decimal(1), Decimal(0))
    scenario = JointOutcome(Identifier("scenario:x"), frozenset())
    with pytest.raises(RiskError, match="unique"):
        assess(snapshot, scenarios=(scenario, scenario))


def test_portfolio_value_objects_fail_closed_on_untyped_and_inconsistent_inputs() -> None:
    with pytest.raises(RiskError, match="market and side"):
        PortfolioPosition("bad", ContractSide.YES, Price.from_string("0.5"), Quantity(1))  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="price and quantity"):
        PortfolioPosition(RACE_A, ContractSide.YES, 0.5, Quantity(1))  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="positive quantity"):
        position(RACE_A, ContractSide.YES, "0.5", 0)
    with pytest.raises(RiskError, match="canonical market"):
        GroupMembership("bad", GroupKind.RACE, RACE)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="Group identifier"):
        GroupMembership(RACE_A, GroupKind.RACE, "bad")  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="Scenario identifier"):
        JointOutcome("bad", frozenset())  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="frozen set"):
        JointOutcome(Identifier("scenario:bad"), {RACE_A})  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="typed records"):
        PortfolioSnapshot(("bad",), Decimal(1), Decimal(1), Decimal(0))  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="Peak equity"):
        PortfolioSnapshot((), Decimal(2), Decimal(1), Decimal(0))
    with pytest.raises(RiskError, match="Kill-switch"):
        PortfolioSnapshot((), Decimal(1), Decimal(1), Decimal(0), 1)  # type: ignore[arg-type]


def test_portfolio_limits_and_assessor_reject_invalid_collections() -> None:
    with pytest.raises(RiskError, match="limits"):
        limits(maximum_gross_exposure=Decimal("NaN"))
    with pytest.raises(RiskError, match="typed kind"):
        limits(group_caps=(("race", RACE, Decimal(1)),))
    with pytest.raises(RiskError, match="bounded and unique"):
        limits(group_caps=((GroupKind.RACE, RACE, Decimal(1)), (GroupKind.RACE, RACE, Decimal(2))))
    snapshot = PortfolioSnapshot((), Decimal(1), Decimal(1), Decimal(0))
    with pytest.raises(RiskError, match="typed portfolio"):
        assess_portfolio(None, (), limits(), (), outcome_space_verified=True)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="explicit"):
        assess_portfolio(snapshot, (), limits(), (), outcome_space_verified=1)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="Memberships"):
        assess_portfolio(snapshot, ("bad",), limits(), (), outcome_space_verified=True)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="Scenarios"):
        assess_portfolio(snapshot, (), limits(), ("bad",), outcome_space_verified=True)  # type: ignore[arg-type]
    with pytest.raises(RiskError, match="Proposed position"):
        assess_portfolio(
            snapshot,
            (),
            limits(),
            (),
            outcome_space_verified=True,
            proposed_position="bad",  # type: ignore[arg-type]
        )


def test_group_caps_and_scenario_membership_are_enforced() -> None:
    snapshot = PortfolioSnapshot(
        (position(RACE_A, ContractSide.YES, "0.5", 10),),
        Decimal(10),
        Decimal(10),
        Decimal(0),
    )
    membership = GroupMembership(RACE_A, GroupKind.FACTOR, Identifier("factor:wave"))
    grouped = assess(
        snapshot,
        memberships=(membership,),
        caps=limits(group_caps=((GroupKind.FACTOR, Identifier("factor:wave"), Decimal(4)),)),
        scenarios=(JointOutcome(Identifier("scenario:no"), frozenset()),),
    )
    assert PortfolioLimitName.GROUP_EXPOSURE in grouped.binding_limits
    with pytest.raises(RiskError, match="outside this portfolio"):
        assess(
            snapshot, scenarios=(JointOutcome(Identifier("scenario:extra"), frozenset({RACE_B})),)
        )


@pytest.mark.parametrize("container", [list, iter])
def test_portfolio_collections_reject_mutable_or_single_use_values(container: Any) -> None:
    with pytest.raises(RiskError, match="immutable tuple"):
        PortfolioSnapshot(container(()), Decimal(1), Decimal(1), Decimal(0))
    with pytest.raises(RiskError, match="immutable tuple"):
        limits(group_caps=container(()))
    snapshot = PortfolioSnapshot((), Decimal(1), Decimal(1), Decimal(0))
    with pytest.raises(RiskError, match="Memberships"):
        assess(snapshot, memberships=container(()))
    with pytest.raises(RiskError, match="Scenarios"):
        assess(snapshot, scenarios=container(()))


def test_missing_group_assignments_or_caps_fail_closed() -> None:
    snapshot = PortfolioSnapshot(
        (position(RACE_A, ContractSide.YES, "0.5", 10),), Decimal(10), Decimal(10), Decimal(0)
    )
    scenarios = (JointOutcome(Identifier("scenario:no"), frozenset()),)
    membership = GroupMembership(RACE_A, GroupKind.RACE, RACE)
    missing_assignment = assess(
        snapshot, caps=limits(group_caps=((GroupKind.RACE, RACE, Decimal(0)),)), scenarios=scenarios
    )
    missing_cap = assess(snapshot, memberships=(membership,), scenarios=scenarios)
    for result in (missing_assignment, missing_cap):
        assert result.action is PortfolioAction.REJECT
        assert PortfolioLimitName.GROUP_COVERAGE in result.binding_limits


def test_portfolio_arithmetic_is_independent_of_caller_context() -> None:
    from decimal import Inexact, localcontext

    snapshot = PortfolioSnapshot(
        (position(RACE_A, ContractSide.YES, "0.123456", 100),),
        Decimal(100),
        Decimal(101),
        Decimal(0),
    )
    scenarios = (JointOutcome(Identifier("scenario:no"), frozenset()),)
    expected = assess(snapshot, scenarios=scenarios)
    with localcontext() as context:
        context.prec = 1
        context.Emax = 1
        context.Emin = -1
        context.traps[Inexact] = True
        assert assess(snapshot, scenarios=scenarios) == expected
