"""Pure portfolio stress and concentration checks for binary long positions."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
from enum import StrEnum

from susqali.domain.values import FractionalFillQuantity, Identifier, MarketKey, Price, Quantity
from susqali.risk.engine import RiskError, _amount


class ContractSide(StrEnum):
    YES = "yes"
    NO = "no"


class GroupKind(StrEnum):
    RACE = "race"
    STATE = "state"
    CHAMBER = "chamber"
    OFFICE = "office"
    PARTY = "party"
    FACTOR = "factor"
    CANDIDATE = "candidate"
    EVENT = "event"
    CONSTRUCTION = "construction"


@dataclass(frozen=True, slots=True)
class PortfolioPosition:
    market: MarketKey
    side: ContractSide
    entry_price: Price
    quantity: Quantity | FractionalFillQuantity
    additional_cost: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if not isinstance(self.market, MarketKey) or not isinstance(self.side, ContractSide):
            raise RiskError("Position market and side must be canonical")
        if not isinstance(self.entry_price, Price) or not isinstance(
            self.quantity, (Quantity, FractionalFillQuantity)
        ):
            raise RiskError("Position price and quantity must be canonical")
        if not _amount(self.additional_cost):
            raise RiskError("Additional cost must be a bounded nonnegative Decimal")
        if self.quantity.units == 0:
            raise RiskError("Portfolio positions must have positive quantity")

    @property
    def cost(self) -> Decimal:
        with localcontext(Context(prec=50)):
            return self.entry_price.decimal() * Decimal(self.quantity.units) + self.additional_cost


@dataclass(frozen=True, slots=True)
class GroupMembership:
    market: MarketKey
    kind: GroupKind
    group_id: Identifier

    def __post_init__(self) -> None:
        if not isinstance(self.market, MarketKey) or not isinstance(self.kind, GroupKind):
            raise RiskError("Group membership must use canonical market and kind")
        if not isinstance(self.group_id, Identifier):
            raise RiskError("Group identifier must be validated")


@dataclass(frozen=True, slots=True)
class JointOutcome:
    """One explicitly supplied joint outcome; members are the markets paying YES."""

    scenario_id: Identifier
    yes_markets: frozenset[MarketKey]

    def __post_init__(self) -> None:
        if not isinstance(self.scenario_id, Identifier):
            raise RiskError("Scenario identifier must be validated")
        if not isinstance(self.yes_markets, frozenset) or any(
            not isinstance(market, MarketKey) for market in self.yes_markets
        ):
            raise RiskError("Scenario outcomes must be a frozen set of canonical markets")


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    positions: tuple[PortfolioPosition, ...]
    equity: Decimal
    peak_equity: Decimal
    session_loss: Decimal
    kill_switch_active: bool = False

    def __post_init__(self) -> None:
        if type(self.positions) is not tuple:
            raise RiskError("Portfolio positions must be an immutable tuple")
        if any(not isinstance(p, PortfolioPosition) for p in self.positions):
            raise RiskError("Portfolio positions must be typed records")
        if not all(_amount(v) for v in (self.equity, self.peak_equity, self.session_loss)):
            raise RiskError("Portfolio equity and loss values must be bounded Decimals")
        if self.peak_equity < self.equity:
            raise RiskError("Peak equity cannot be below current equity")
        if type(self.kill_switch_active) is not bool:
            raise RiskError("Kill-switch state must be explicit boolean")


@dataclass(frozen=True, slots=True)
class PortfolioLimits:
    maximum_gross_exposure: Decimal
    maximum_drawdown: Decimal
    maximum_session_loss: Decimal
    maximum_scenario_loss: Decimal
    group_caps: tuple[tuple[GroupKind, Identifier, Decimal], ...] = ()

    def __post_init__(self) -> None:
        if not all(
            _amount(v)
            for v in (
                self.maximum_gross_exposure,
                self.maximum_drawdown,
                self.maximum_session_loss,
                self.maximum_scenario_loss,
            )
        ):
            raise RiskError("Portfolio limits must be bounded nonnegative Decimals")
        if type(self.group_caps) is not tuple or any(
            type(item) is not tuple or len(item) != 3 for item in self.group_caps
        ):
            raise RiskError("Group caps must be an immutable tuple of triples")
        keys: set[tuple[GroupKind, Identifier]] = set()
        for kind, group_id, cap in self.group_caps:
            if not isinstance(kind, GroupKind) or not isinstance(group_id, Identifier):
                raise RiskError("Group caps must use typed kind and identifier")
            if not _amount(cap) or (kind, group_id) in keys:
                raise RiskError("Group cap must be bounded and unique")
            keys.add((kind, group_id))


class PortfolioLimitName(StrEnum):
    KILL_SWITCH = "kill_switch"
    GROSS_EXPOSURE = "maximum_gross_exposure"
    GROUP_EXPOSURE = "group_exposure"
    GROUP_COVERAGE = "group_coverage_incomplete"
    DRAWDOWN = "maximum_drawdown"
    SESSION_LOSS = "maximum_session_loss"
    SCENARIO_COVERAGE = "scenario_coverage_unverified"
    SCENARIO_LOSS = "maximum_scenario_loss"


class PortfolioAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class ScenarioLoss:
    scenario_id: Identifier
    loss: Decimal


@dataclass(frozen=True, slots=True)
class PortfolioDecision:
    action: PortfolioAction
    binding_limits: tuple[PortfolioLimitName, ...]
    gross_exposure: Decimal
    group_exposures: tuple[tuple[GroupKind, Identifier, Decimal], ...]
    drawdown: Decimal
    session_loss: Decimal
    scenario_losses: tuple[ScenarioLoss, ...]
    worst_case_loss: Decimal | None


def assess_portfolio(
    snapshot: PortfolioSnapshot,
    memberships: tuple[GroupMembership, ...],
    limits: PortfolioLimits,
    scenarios: tuple[JointOutcome, ...],
    *,
    outcome_space_verified: bool,
    proposed_position: PortfolioPosition | None = None,
) -> PortfolioDecision:
    """Conservative read-only assessment; unavailable scenario proof fails closed."""
    if not isinstance(snapshot, PortfolioSnapshot) or not isinstance(limits, PortfolioLimits):
        raise RiskError("Expected typed portfolio snapshot and limits")
    if type(outcome_space_verified) is not bool:
        raise RiskError("Scenario-space verification must be explicit")
    if type(memberships) is not tuple:
        raise RiskError("Memberships must be an immutable tuple")
    if type(scenarios) is not tuple:
        raise RiskError("Scenarios must be an immutable tuple")
    if any(not isinstance(item, GroupMembership) for item in memberships):
        raise RiskError("Memberships must be typed records")
    if any(not isinstance(item, JointOutcome) for item in scenarios):
        raise RiskError("Scenarios must be typed records")
    if proposed_position is not None and not isinstance(proposed_position, PortfolioPosition):
        raise RiskError("Proposed position must be a typed record")
    if len({s.scenario_id for s in scenarios}) != len(scenarios):
        raise RiskError("Scenario identifiers must be unique")

    with localcontext(Context(prec=50)):
        positions = snapshot.positions + (
            (proposed_position,) if proposed_position is not None else ()
        )
        gross = sum((position.cost for position in positions), Decimal(0))
        grouped: dict[tuple[GroupKind, Identifier], Decimal] = {}
        membership_map: dict[MarketKey, set[tuple[GroupKind, Identifier]]] = {}
        for membership in memberships:
            membership_map.setdefault(membership.market, set()).add(
                (membership.kind, membership.group_id)
            )
        for position in positions:
            for key in membership_map.get(position.market, set()):
                grouped[key] = grouped.get(key, Decimal(0)) + position.cost
        drawdown = snapshot.peak_equity - snapshot.equity

        scenario_losses: list[ScenarioLoss] = []
        portfolio_markets = {position.market for position in positions}
        for scenario in scenarios:
            if not scenario.yes_markets.issubset(portfolio_markets):
                raise RiskError("Scenario contains markets outside this portfolio")
            total_pnl = Decimal(0)
            for position in positions:
                yes_paid = position.market in scenario.yes_markets
                wins = yes_paid if position.side is ContractSide.YES else not yes_paid
                payout = Decimal(position.quantity.units if wins else 0)
                total_pnl += payout - position.cost
            scenario_losses.append(ScenarioLoss(scenario.scenario_id, max(Decimal(0), -total_pnl)))

    violations: list[PortfolioLimitName] = []
    if snapshot.kill_switch_active:
        violations.append(PortfolioLimitName.KILL_SWITCH)
    if gross > limits.maximum_gross_exposure:
        violations.append(PortfolioLimitName.GROSS_EXPOSURE)
    cap_keys = {(kind, group_id) for kind, group_id, _ in limits.group_caps}
    required_kinds = {kind for kind, _ in cap_keys}
    # Every position must be classified for each configured concentration axis.
    # An assigned group also requires a cap; absent configuration is not unlimited.
    if any(
        not required_kinds.issubset({kind for kind, _ in membership_map.get(p.market, set())})
        or not membership_map.get(p.market, set()).issubset(cap_keys)
        for p in positions
    ):
        violations.append(PortfolioLimitName.GROUP_COVERAGE)
    for (kind, group_id), amount in grouped.items():
        cap = next((c for k, g, c in limits.group_caps if (k, g) == (kind, group_id)), None)
        if cap is not None and amount > cap:
            violations.append(PortfolioLimitName.GROUP_EXPOSURE)
    if drawdown > limits.maximum_drawdown:
        violations.append(PortfolioLimitName.DRAWDOWN)
    if snapshot.session_loss > limits.maximum_session_loss:
        violations.append(PortfolioLimitName.SESSION_LOSS)
    if not outcome_space_verified or not scenarios:
        violations.append(PortfolioLimitName.SCENARIO_COVERAGE)
    worst = max((item.loss for item in scenario_losses), default=None)
    if worst is not None and worst > limits.maximum_scenario_loss:
        violations.append(PortfolioLimitName.SCENARIO_LOSS)
    return PortfolioDecision(
        action=PortfolioAction.REJECT if violations else PortfolioAction.APPROVE,
        binding_limits=tuple(dict.fromkeys(violations)),
        gross_exposure=gross,
        group_exposures=tuple(
            (k, g, v)
            for (k, g), v in sorted(grouped.items(), key=lambda x: (x[0][0].value, x[0][1].value))
        ),
        drawdown=drawdown,
        session_loss=snapshot.session_loss,
        scenario_losses=tuple(scenario_losses),
        worst_case_loss=worst,
    )
