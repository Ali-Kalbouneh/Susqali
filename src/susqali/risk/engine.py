"""Per-order, per-contract, and free-balance risk gates for binary buys."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
from enum import StrEnum

from susqali.domain.values import Identifier, MarketKey, Price, Quantity


class RiskError(ValueError):
    """Invalid research-risk input or inconsistent decision record."""


def _amount(value: Decimal) -> bool:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        return False
    parts = value.as_tuple()
    return (
        # Canonical six-place prices times eighteen-place executed quantities.
        len(parts.digits) <= 43
        and isinstance(parts.exponent, int)
        and -24 <= parts.exponent <= 18
        and value.adjusted() <= 18
    )


@dataclass(frozen=True, slots=True)
class RiskLimits:
    maximum_order_notional: Decimal
    maximum_contract_notional: Decimal
    minimum_free_balance: Decimal

    def __post_init__(self) -> None:
        if not all(
            _amount(value)
            for value in (
                self.maximum_order_notional,
                self.maximum_contract_notional,
                self.minimum_free_balance,
            )
        ):
            raise RiskError("Risk limits must be finite, nonnegative bounded Decimals")


@dataclass(frozen=True, slots=True)
class MarketExposure:
    market: MarketKey
    worst_case_loss: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.market, MarketKey):
            raise RiskError("Exposure market must be canonical")
        if not _amount(self.worst_case_loss):
            raise RiskError("Existing worst-case loss must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class RiskSnapshot:
    free_balance: Decimal
    contract_exposures: tuple[MarketExposure, ...] = ()

    def __post_init__(self) -> None:
        if not _amount(self.free_balance):
            raise RiskError("Free balance must be a finite nonnegative Decimal")
        if type(self.contract_exposures) is not tuple:
            raise RiskError("Contract exposures must be an immutable tuple")
        if any(not isinstance(item, MarketExposure) for item in self.contract_exposures):
            raise RiskError("Contract exposures must be typed records")
        markets = tuple(item.market for item in self.contract_exposures)
        if len(set(markets)) != len(markets):
            raise RiskError("Snapshot may contain only one exposure per canonical market")


@dataclass(frozen=True, slots=True)
class OrderRiskRequest:
    request_id: Identifier
    market: MarketKey
    limit_price: Price
    quantity: Quantity
    additional_cost: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, Identifier):
            raise RiskError("Risk request identifier must be validated")
        if not isinstance(self.market, MarketKey):
            raise RiskError("Risk request market must be canonical")
        if not isinstance(self.limit_price, Price) or not isinstance(self.quantity, Quantity):
            raise RiskError("Risk request price and quantity must use canonical types")
        if not _amount(self.additional_cost):
            raise RiskError("Additional cost must be a bounded nonnegative Decimal")
        if self.quantity.units == 0:
            raise RiskError("Risk request quantity must be positive")

    @property
    def worst_case_loss(self) -> Decimal:
        """For a binary buy, amount paid is the maximum loss before fees."""
        with localcontext(Context(prec=50)):
            return self.limit_price.cost(self.quantity) + self.additional_cost


class RiskAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class RiskLimitName(StrEnum):
    ORDER_NOTIONAL = "maximum_order_notional"
    CONTRACT_EXPOSURE = "maximum_contract_notional"
    FREE_BALANCE = "minimum_free_balance"


@dataclass(frozen=True, slots=True)
class RiskDecision:
    request_id: Identifier
    action: RiskAction
    binding_limits: tuple[RiskLimitName, ...]
    order_worst_case_loss: Decimal
    contract_exposure_before: Decimal
    contract_exposure_after: Decimal
    free_balance_before: Decimal
    free_balance_after: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, Identifier) or not isinstance(self.action, RiskAction):
            raise RiskError("Risk decision identity and action must be typed")
        if any(
            not _amount(value)
            for value in (
                self.order_worst_case_loss,
                self.contract_exposure_before,
                self.contract_exposure_after,
                self.free_balance_before,
                self.free_balance_after,
            )
        ):
            raise RiskError("Risk decision amounts must be finite, nonnegative Decimals")
        if type(self.binding_limits) is not tuple:
            raise RiskError("Binding limits must be an immutable tuple")
        if any(not isinstance(limit, RiskLimitName) for limit in self.binding_limits):
            raise RiskError("Binding limits must use typed names")
        if self.action is RiskAction.APPROVE and self.binding_limits:
            raise RiskError("Approved decisions cannot have binding limits")
        if self.action is RiskAction.REJECT and not self.binding_limits:
            raise RiskError("Rejected decisions must identify a binding limit")


def assess_order(
    request: OrderRiskRequest,
    snapshot: RiskSnapshot,
    limits: RiskLimits,
) -> RiskDecision:
    """Pure pre-trade check; never mutates the snapshot or creates an order intent."""
    if not isinstance(request, OrderRiskRequest):
        raise RiskError("Expected a typed order-risk request")
    if not isinstance(snapshot, RiskSnapshot) or not isinstance(limits, RiskLimits):
        raise RiskError("Expected typed risk snapshot and limits")
    order_loss = request.worst_case_loss
    existing = next(
        (
            exposure.worst_case_loss
            for exposure in snapshot.contract_exposures
            if exposure.market == request.market
        ),
        Decimal(0),
    )
    # Valid operands need at most 38 digits including a carry. Do not inherit
    # caller precision, exponent bounds, or traps into deterministic arithmetic.
    with localcontext(Context(prec=50)):
        post_exposure = existing + order_loss
        post_balance = snapshot.free_balance - order_loss
    violations: list[RiskLimitName] = []
    if order_loss > limits.maximum_order_notional:
        violations.append(RiskLimitName.ORDER_NOTIONAL)
    if post_exposure > limits.maximum_contract_notional:
        violations.append(RiskLimitName.CONTRACT_EXPOSURE)
    if post_balance < limits.minimum_free_balance:
        violations.append(RiskLimitName.FREE_BALANCE)
    return RiskDecision(
        request_id=request.request_id,
        action=RiskAction.REJECT if violations else RiskAction.APPROVE,
        binding_limits=tuple(violations),
        order_worst_case_loss=order_loss,
        contract_exposure_before=existing,
        contract_exposure_after=post_exposure if not violations else existing,
        free_balance_before=snapshot.free_balance,
        free_balance_after=post_balance if not violations else snapshot.free_balance,
    )
