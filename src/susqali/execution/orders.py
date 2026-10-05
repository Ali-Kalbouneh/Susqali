"""Pure, fail-closed order lifecycle and reconciliation transitions."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Context, Decimal, localcontext
from enum import StrEnum

from susqali.domain.values import FractionalFillQuantity, Identifier, Quantity, fill_quantity


class OrderStateError(ValueError):
    """Invalid order state, event, or reconciliation evidence."""


class OrderStatus(StrEnum):
    PLANNED = "planned"
    RISK_APPROVED = "risk_approved"
    SUBMITTED = "submitted"
    ACKNOWLEDGED = "acknowledged"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class OrderEventKind(StrEnum):
    APPROVE_RISK = "approve_risk"
    SUBMIT = "submit"
    ACKNOWLEDGE = "acknowledge"
    PARTIAL_FILL = "partial_fill"
    FILL = "fill"
    REQUEST_CANCEL = "request_cancel"
    CONFIRM_CANCEL = "confirm_cancel"
    REJECT = "reject"
    EXPIRE = "expire"
    SUBMIT_TIMEOUT = "submit_timeout"
    CANCEL_TIMEOUT = "cancel_timeout"
    RECONCILIATION_MISMATCH = "reconciliation_mismatch"


@dataclass(frozen=True, slots=True)
class OrderFill:
    fill_id: Identifier
    quantity: Quantity | FractionalFillQuantity

    def __post_init__(self) -> None:
        if (
            not isinstance(self.fill_id, Identifier)
            or not isinstance(self.quantity, (Quantity, FractionalFillQuantity))
            or self.quantity.units == 0
        ):
            raise OrderStateError("Fill identity and positive quantity must be validated")


def _validate_fills(fills: tuple[OrderFill, ...], total: Quantity | FractionalFillQuantity) -> None:
    if type(fills) is not tuple or any(not isinstance(item, OrderFill) for item in fills):
        raise OrderStateError("Fill ledger must be an immutable tuple of typed fills")
    if len({item.fill_id for item in fills}) != len(fills):
        raise OrderStateError("Fill identities must be unique")
    with localcontext(Context(prec=80)):
        summed = sum((Decimal(item.quantity.units) for item in fills), Decimal(0))
    if summed != total.units:
        raise OrderStateError("Fill ledger must reconcile with cumulative quantity")


@dataclass(frozen=True, slots=True)
class OrderState:
    order_id: Identifier
    requested_quantity: Quantity
    status: OrderStatus = OrderStatus.PLANNED
    filled_quantity: Quantity | FractionalFillQuantity = field(default_factory=lambda: Quantity(0))
    venue_order_id: Identifier | None = None
    fills: tuple[OrderFill, ...] = ()
    uncertain_from: OrderStatus | None = None
    accepted_quantity: Quantity | None = None

    @property
    def executable_quantity(self) -> Quantity:
        return self.accepted_quantity or self.requested_quantity

    def __post_init__(self) -> None:
        if (
            not isinstance(self.order_id, Identifier)
            or not isinstance(self.requested_quantity, Quantity)
            or not isinstance(self.filled_quantity, (Quantity, FractionalFillQuantity))
        ):
            raise OrderStateError("Order identifiers and quantities must be validated")
        _validate_fills(self.fills, self.filled_quantity)
        if self.accepted_quantity is not None and (
            not isinstance(self.accepted_quantity, Quantity)
            or not 0 < self.accepted_quantity.units <= self.requested_quantity.units
        ):
            raise OrderStateError(
                "Accepted quantity must be positive and within the original request"
            )
        if self.uncertain_from is not None and (
            not isinstance(self.uncertain_from, OrderStatus)
            or self.status not in (OrderStatus.UNKNOWN, OrderStatus.RECONCILIATION_REQUIRED)
        ):
            raise OrderStateError("Uncertainty provenance requires an unresolved state")
        if not isinstance(self.status, OrderStatus):
            raise OrderStateError("Order status must be typed")
        if self.venue_order_id is not None and not isinstance(self.venue_order_id, Identifier):
            raise OrderStateError("Venue order ID must be validated")
        if self.requested_quantity.units == 0:
            raise OrderStateError("Order quantity must be positive")
        if self.filled_quantity.units > self.executable_quantity.units:
            raise OrderStateError("Filled quantity cannot exceed the requested quantity")
        if (
            self.status in (OrderStatus.CANCELLED, OrderStatus.EXPIRED)
            and self.filled_quantity == self.executable_quantity
        ):
            raise OrderStateError("Closed unfilled status must leave quantity unfilled")
        if self.status is OrderStatus.FILLED and (self.filled_quantity != self.executable_quantity):
            raise OrderStateError("Filled status requires the full requested quantity")
        if self.status is OrderStatus.PARTIALLY_FILLED and not (
            0 < self.filled_quantity.units < self.executable_quantity.units
        ):
            raise OrderStateError("Partial-fill status requires a strict partial quantity")
        if (
            self.status
            in {
                OrderStatus.PLANNED,
                OrderStatus.RISK_APPROVED,
                OrderStatus.SUBMITTED,
                OrderStatus.ACKNOWLEDGED,
                OrderStatus.REJECTED,
            }
            and self.filled_quantity.units
        ):
            raise OrderStateError("Order status conflicts with nonzero filled quantity")
        if (
            self.status
            in {
                OrderStatus.ACKNOWLEDGED,
                OrderStatus.PARTIALLY_FILLED,
                OrderStatus.FILLED,
                OrderStatus.CANCEL_REQUESTED,
                OrderStatus.CANCELLED,
                OrderStatus.EXPIRED,
            }
            and self.venue_order_id is None
        ):
            raise OrderStateError("Observed venue order status requires venue identity")


@dataclass(frozen=True, slots=True)
class OrderEvent:
    kind: OrderEventKind
    fill_quantity: Quantity | FractionalFillQuantity | None = None
    venue_order_id: Identifier | None = None
    fill_id: Identifier | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, OrderEventKind):
            raise OrderStateError("Order event kind must be typed")
        if self.fill_quantity is not None and not isinstance(
            self.fill_quantity, (Quantity, FractionalFillQuantity)
        ):
            raise OrderStateError("Fill quantity must be validated")
        if self.venue_order_id is not None and not isinstance(self.venue_order_id, Identifier):
            raise OrderStateError("Venue order ID must be validated")
        if self.kind in (OrderEventKind.PARTIAL_FILL, OrderEventKind.FILL):
            if self.fill_quantity is None or self.fill_quantity.units == 0:
                raise OrderStateError("Fill events require a positive quantity")
            if not isinstance(self.fill_id, Identifier):
                raise OrderStateError("Fill events require a validated fill identity")
        elif self.fill_id is not None:
            raise OrderStateError("Only fill events may carry a fill identity")
        elif self.fill_quantity is not None:
            raise OrderStateError("Only fill events may carry a fill quantity")
        if self.kind is OrderEventKind.ACKNOWLEDGE:
            if self.venue_order_id is None:
                raise OrderStateError("Acknowledgement requires the venue order ID")
        elif self.venue_order_id is not None:
            raise OrderStateError("Only acknowledgement may carry the venue order ID")


@dataclass(frozen=True, slots=True)
class VenueOrderSnapshot:
    """Authoritative lookup result supplied by an external reconciliation layer."""

    order_id: Identifier
    found: bool
    status: OrderStatus | None = None
    filled_quantity: Quantity | FractionalFillQuantity = field(default_factory=lambda: Quantity(0))
    venue_order_id: Identifier | None = None
    fills: tuple[OrderFill, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, Identifier) or type(self.found) is not bool:
            raise OrderStateError("Reconciliation identity and found flag must be valid")
        if not isinstance(self.filled_quantity, (Quantity, FractionalFillQuantity)):
            raise OrderStateError("Reconciled quantity must be validated")
        if self.venue_order_id is not None and not isinstance(self.venue_order_id, Identifier):
            raise OrderStateError("Reconciled venue order ID must be validated")
        _validate_fills(self.fills, self.filled_quantity)
        if self.found:
            if not isinstance(self.status, OrderStatus) or self.status not in {
                OrderStatus.ACKNOWLEDGED,
                OrderStatus.PARTIALLY_FILLED,
                OrderStatus.FILLED,
                OrderStatus.CANCELLED,
                OrderStatus.REJECTED,
                OrderStatus.EXPIRED,
            }:
                raise OrderStateError("Found reconciliation requires an observed venue status")
            if self.venue_order_id is None:
                raise OrderStateError("Found reconciliation requires the venue order ID")
        elif any((self.status is not None, self.filled_quantity.units, self.venue_order_id)):
            raise OrderStateError("Not-found reconciliation cannot assert order state")


_ALLOWED: dict[tuple[OrderStatus, OrderEventKind], OrderStatus] = {
    (OrderStatus.PLANNED, OrderEventKind.APPROVE_RISK): OrderStatus.RISK_APPROVED,
    (OrderStatus.RISK_APPROVED, OrderEventKind.SUBMIT): OrderStatus.SUBMITTED,
    (OrderStatus.RISK_APPROVED, OrderEventKind.REJECT): OrderStatus.REJECTED,
    (OrderStatus.SUBMITTED, OrderEventKind.ACKNOWLEDGE): OrderStatus.ACKNOWLEDGED,
    (OrderStatus.SUBMITTED, OrderEventKind.SUBMIT_TIMEOUT): OrderStatus.UNKNOWN,
    (OrderStatus.SUBMITTED, OrderEventKind.REJECT): OrderStatus.REJECTED,
    (OrderStatus.ACKNOWLEDGED, OrderEventKind.PARTIAL_FILL): OrderStatus.PARTIALLY_FILLED,
    (OrderStatus.ACKNOWLEDGED, OrderEventKind.FILL): OrderStatus.FILLED,
    (OrderStatus.ACKNOWLEDGED, OrderEventKind.REQUEST_CANCEL): OrderStatus.CANCEL_REQUESTED,
    (OrderStatus.ACKNOWLEDGED, OrderEventKind.EXPIRE): OrderStatus.EXPIRED,
    (OrderStatus.PARTIALLY_FILLED, OrderEventKind.PARTIAL_FILL): OrderStatus.PARTIALLY_FILLED,
    (OrderStatus.PARTIALLY_FILLED, OrderEventKind.FILL): OrderStatus.FILLED,
    (OrderStatus.PARTIALLY_FILLED, OrderEventKind.REQUEST_CANCEL): OrderStatus.CANCEL_REQUESTED,
    (OrderStatus.PARTIALLY_FILLED, OrderEventKind.EXPIRE): OrderStatus.EXPIRED,
    (OrderStatus.CANCEL_REQUESTED, OrderEventKind.PARTIAL_FILL): OrderStatus.CANCEL_REQUESTED,
    (OrderStatus.CANCEL_REQUESTED, OrderEventKind.FILL): OrderStatus.FILLED,
    (OrderStatus.CANCEL_REQUESTED, OrderEventKind.CONFIRM_CANCEL): OrderStatus.CANCELLED,
    (OrderStatus.CANCEL_REQUESTED, OrderEventKind.CANCEL_TIMEOUT): OrderStatus.UNKNOWN,
}


def transition_order(state: OrderState, event: OrderEvent) -> OrderState:
    """Apply one validated lifecycle event; invalid transitions never mutate state."""
    if not isinstance(state, OrderState) or not isinstance(event, OrderEvent):
        raise OrderStateError("Transition requires typed order state and event")
    if event.fill_id is not None:
        previous = next((fill for fill in state.fills if fill.fill_id == event.fill_id), None)
        if previous is not None:
            if previous.quantity != event.fill_quantity:
                raise OrderStateError("Duplicate fill identity has conflicting quantity")
            return state
    if event.kind is OrderEventKind.RECONCILIATION_MISMATCH:
        if state.status in {
            OrderStatus.PLANNED,
            OrderStatus.RISK_APPROVED,
            OrderStatus.UNKNOWN,
            OrderStatus.RECONCILIATION_REQUIRED,
        }:
            raise OrderStateError("Order status cannot enter reconciliation-required")
        return replace(
            state, status=OrderStatus.RECONCILIATION_REQUIRED, uncertain_from=state.status
        )
    new_status = _ALLOWED.get((state.status, event.kind))
    if new_status is None:
        raise OrderStateError("Order event is not valid from the current status")
    filled = state.filled_quantity.units
    fills = state.fills
    if event.fill_quantity is not None:
        with localcontext(Context(prec=80)):
            combined = Decimal(filled) + Decimal(event.fill_quantity.units)
        if combined > state.executable_quantity.units:
            raise OrderStateError("Fill event exceeds remaining order quantity")
        with localcontext(Context(prec=80)):
            filled = Decimal(filled) + Decimal(event.fill_quantity.units)
        partial = filled < state.executable_quantity.units
        if (event.kind is OrderEventKind.PARTIAL_FILL) != partial:
            raise OrderStateError("Fill event quantity does not match event kind")
        new_status = (
            (
                OrderStatus.CANCEL_REQUESTED
                if state.status is OrderStatus.CANCEL_REQUESTED
                else OrderStatus.PARTIALLY_FILLED
            )
            if partial
            else OrderStatus.FILLED
        )
        assert event.fill_id is not None
        fills = (*fills, OrderFill(event.fill_id, event.fill_quantity))
    return OrderState(
        state.order_id,
        state.requested_quantity,
        new_status,
        fill_quantity(filled),
        event.venue_order_id if event.kind is OrderEventKind.ACKNOWLEDGE else state.venue_order_id,
        fills,
        state.status if new_status is OrderStatus.UNKNOWN else None,
        state.accepted_quantity,
    )


def reconcile_order(state: OrderState, snapshot: VenueOrderSnapshot) -> OrderState:
    """Resolve UNKNOWN only from a matching venue snapshot; absence stays UNKNOWN."""
    if not isinstance(state, OrderState) or not isinstance(snapshot, VenueOrderSnapshot):
        raise OrderStateError("Reconciliation requires typed order and venue snapshot")
    if state.status not in (OrderStatus.UNKNOWN, OrderStatus.RECONCILIATION_REQUIRED):
        raise OrderStateError("Only unknown or mismatched orders can be reconciled")
    if state.order_id != snapshot.order_id:
        raise OrderStateError("Reconciliation order identity does not match")
    if not snapshot.found:
        return replace(state, status=OrderStatus.UNKNOWN)
    if state.venue_order_id not in (None, snapshot.venue_order_id):
        raise OrderStateError("Reconciliation venue identity conflicts")
    if (
        state.uncertain_from
        in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.EXPIRED)
        and snapshot.status is not state.uncertain_from
    ):
        raise OrderStateError("Reconciliation cannot reopen or change a confirmed terminal order")
    assert snapshot.status is not None
    if snapshot.filled_quantity.units < state.filled_quantity.units:
        raise OrderStateError("Reconciliation cannot decrease observed fills")
    known = {fill.fill_id: fill.quantity for fill in snapshot.fills}
    if any(known.get(fill.fill_id) != fill.quantity for fill in state.fills):
        raise OrderStateError("Reconciliation conflicts with observed fill identities")
    if snapshot.filled_quantity.units > state.executable_quantity.units:
        raise OrderStateError("Reconciled fill exceeds requested quantity")
    if snapshot.status is OrderStatus.FILLED and (
        snapshot.filled_quantity != state.executable_quantity
    ):
        raise OrderStateError("Reconciled filled status requires full quantity")
    if snapshot.status is OrderStatus.PARTIALLY_FILLED and not (
        0 < snapshot.filled_quantity.units < state.executable_quantity.units
    ):
        raise OrderStateError("Reconciled partial status requires partial quantity")
    if snapshot.status in (OrderStatus.ACKNOWLEDGED, OrderStatus.REJECTED) and (
        snapshot.filled_quantity.units != 0
    ):
        raise OrderStateError("Reconciled status conflicts with filled quantity")
    if snapshot.status in (OrderStatus.CANCELLED, OrderStatus.EXPIRED) and (
        snapshot.filled_quantity.units >= state.executable_quantity.units
    ):
        raise OrderStateError("Cancelled status must leave quantity unfilled")
    return OrderState(
        state.order_id,
        state.requested_quantity,
        snapshot.status,
        snapshot.filled_quantity,
        snapshot.venue_order_id,
        snapshot.fills,
        accepted_quantity=state.accepted_quantity,
    )
