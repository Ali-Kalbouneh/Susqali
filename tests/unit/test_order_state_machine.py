from dataclasses import replace
from typing import cast

import pytest

from susqali.domain.values import FractionalFillQuantity, Identifier, Quantity, fill_quantity
from susqali.execution.orders import (
    OrderEvent,
    OrderEventKind,
    OrderFill,
    OrderState,
    OrderStateError,
    OrderStatus,
    VenueOrderSnapshot,
    reconcile_order,
    transition_order,
)

ZERO_QUANTITY = Quantity(0)
ORDER_ID = Identifier("local:order")
VENUE_ID = Identifier("venue:order")


def event(
    kind: OrderEventKind,
    fill_quantity: Quantity | FractionalFillQuantity | None = None,
    venue_order_id: Identifier | None = None,
) -> OrderEvent:
    return OrderEvent(
        kind,
        fill_quantity,
        venue_order_id,
        Identifier("fill:new")
        if kind in (OrderEventKind.PARTIAL_FILL, OrderEventKind.FILL)
        else None,
    )


def snapshot(
    order_id: Identifier,
    found: bool,
    status: OrderStatus | None = None,
    filled_quantity: Quantity = ZERO_QUANTITY,
    venue_order_id: Identifier | None = None,
) -> VenueOrderSnapshot:
    fills = (
        (OrderFill(Identifier("snapshot:fill"), filled_quantity),)
        if isinstance(filled_quantity, Quantity) and filled_quantity.units
        else ()
    )
    return VenueOrderSnapshot(order_id, found, status, filled_quantity, venue_order_id, fills)


EXPECTED_TRANSITIONS = {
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


def state_for(status: OrderStatus) -> OrderState:
    filled = Quantity(2) if status is OrderStatus.PARTIALLY_FILLED else Quantity(0)
    if status is OrderStatus.FILLED:
        filled = Quantity(5)
    return OrderState(
        ORDER_ID,
        Quantity(5),
        status,
        filled,
        VENUE_ID,
        (OrderFill(Identifier("fill:initial"), filled),) if filled.units else (),
    )


def event_for(kind: OrderEventKind, status: OrderStatus) -> OrderEvent:
    if kind is OrderEventKind.ACKNOWLEDGE:
        return event(kind, venue_order_id=VENUE_ID)
    if kind is OrderEventKind.PARTIAL_FILL:
        return event(kind, fill_quantity=Quantity(1))
    if kind is OrderEventKind.FILL:
        remaining = 5 - state_for(status).filled_quantity.units
        return event(kind, fill_quantity=fill_quantity(remaining or 1))
    return event(kind)


@pytest.mark.parametrize("status", list(OrderStatus))
@pytest.mark.parametrize("kind", list(OrderEventKind))
def test_every_status_event_pair_is_explicitly_valid_or_rejected(
    status: OrderStatus, kind: OrderEventKind
) -> None:
    state = state_for(status)
    event = event_for(kind, status)
    target = EXPECTED_TRANSITIONS.get((status, kind))
    if kind is OrderEventKind.RECONCILIATION_MISMATCH and status in {
        OrderStatus.SUBMITTED,
        OrderStatus.ACKNOWLEDGED,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.CANCEL_REQUESTED,
        OrderStatus.FILLED,
        OrderStatus.CANCELLED,
        OrderStatus.REJECTED,
        OrderStatus.EXPIRED,
    }:
        assert transition_order(state, event).status is OrderStatus.RECONCILIATION_REQUIRED
    elif target is None:
        with pytest.raises(OrderStateError):
            transition_order(state, event)
    else:
        result = transition_order(state, event)
        assert result.status is target


def test_full_fill_from_partially_filled_and_cancel_requested_finishes_order() -> None:
    partial = state_for(OrderStatus.PARTIALLY_FILLED)
    result = transition_order(partial, event(OrderEventKind.FILL, Quantity(3)))
    assert result.status is OrderStatus.FILLED
    assert result.filled_quantity == Quantity(5)

    cancelling = state_for(OrderStatus.CANCEL_REQUESTED)
    result = transition_order(cancelling, event(OrderEventKind.FILL, Quantity(5)))
    assert result.status is OrderStatus.FILLED


def test_partial_fill_cannot_consume_entire_remaining_quantity() -> None:
    with pytest.raises(OrderStateError, match="event quantity"):
        transition_order(
            state_for(OrderStatus.PARTIALLY_FILLED),
            event(OrderEventKind.PARTIAL_FILL, Quantity(3)),
        )


def test_submit_timeout_becomes_unknown_and_blocks_resubmission_until_reconciled() -> None:
    state = replace(state_for(OrderStatus.SUBMITTED), venue_order_id=None)
    unknown = transition_order(state, event(OrderEventKind.SUBMIT_TIMEOUT))
    assert unknown.status is OrderStatus.UNKNOWN
    with pytest.raises(OrderStateError):
        transition_order(unknown, event(OrderEventKind.SUBMIT))
    assert (
        reconcile_order(
            unknown,
            snapshot(ORDER_ID, False),
        ).status
        is OrderStatus.UNKNOWN
    )


@pytest.mark.parametrize(
    ("venue_status", "filled", "expected"),
    [
        (OrderStatus.ACKNOWLEDGED, 0, OrderStatus.ACKNOWLEDGED),
        (OrderStatus.PARTIALLY_FILLED, 2, OrderStatus.PARTIALLY_FILLED),
        (OrderStatus.FILLED, 5, OrderStatus.FILLED),
        (OrderStatus.CANCELLED, 2, OrderStatus.CANCELLED),
        (OrderStatus.REJECTED, 0, OrderStatus.REJECTED),
        (OrderStatus.EXPIRED, 2, OrderStatus.EXPIRED),
    ],
)
def test_unknown_order_resolves_only_to_matching_venue_snapshot(
    venue_status: OrderStatus, filled: int, expected: OrderStatus
) -> None:
    unknown = state_for(OrderStatus.UNKNOWN)
    resolved = reconcile_order(
        unknown,
        snapshot(ORDER_ID, True, venue_status, Quantity(filled), VENUE_ID),
    )
    assert resolved.status is expected
    assert resolved.venue_order_id == VENUE_ID


def test_reconciliation_mismatch_requires_verified_matching_order_and_valid_quantities() -> None:
    unresolved = transition_order(
        state_for(OrderStatus.ACKNOWLEDGED),
        event(OrderEventKind.RECONCILIATION_MISMATCH),
    )
    assert unresolved.status is OrderStatus.RECONCILIATION_REQUIRED
    with pytest.raises(OrderStateError, match="identity"):
        reconcile_order(unresolved, snapshot(Identifier("other:order"), False))
    with pytest.raises(OrderStateError, match="conflicts"):
        reconcile_order(
            unresolved,
            snapshot(
                ORDER_ID,
                True,
                OrderStatus.ACKNOWLEDGED,
                Quantity(0),
                Identifier("venue:different"),
            ),
        )
    with pytest.raises(OrderStateError, match="full quantity"):
        reconcile_order(
            unresolved,
            snapshot(ORDER_ID, True, OrderStatus.FILLED, Quantity(4), VENUE_ID),
        )


@pytest.mark.parametrize(
    "args",
    [
        ("bad-id", Quantity(5), OrderStatus.PLANNED, Quantity(0), None),
        (ORDER_ID, "bad-quantity", OrderStatus.PLANNED, Quantity(0), None),
        (ORDER_ID, Quantity(5), "planned", Quantity(0), None),
        (ORDER_ID, Quantity(5), OrderStatus.PLANNED, "bad-quantity", None),
        (ORDER_ID, Quantity(5), OrderStatus.PLANNED, Quantity(0), "bad-venue-id"),
        (ORDER_ID, Quantity(0), OrderStatus.PLANNED, Quantity(0), None),
        (ORDER_ID, Quantity(5), OrderStatus.PLANNED, Quantity(6), None),
        (ORDER_ID, Quantity(5), OrderStatus.FILLED, Quantity(4), VENUE_ID),
        (ORDER_ID, Quantity(5), OrderStatus.PARTIALLY_FILLED, Quantity(0), VENUE_ID),
        (ORDER_ID, Quantity(5), OrderStatus.ACKNOWLEDGED, Quantity(1), VENUE_ID),
        (ORDER_ID, Quantity(5), OrderStatus.ACKNOWLEDGED, Quantity(0), None),
    ],
)
def test_order_state_constructor_rejects_inconsistent_records(args: tuple[object, ...]) -> None:
    with pytest.raises(OrderStateError):
        OrderState(*args)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "args",
    [
        ("acknowledge", None, None),
        (OrderEventKind.PARTIAL_FILL, "bad-quantity", None),
        (OrderEventKind.ACKNOWLEDGE, None, "bad-venue-id"),
        (OrderEventKind.PARTIAL_FILL, None, None),
        (OrderEventKind.FILL, Quantity(0), None),
        (OrderEventKind.SUBMIT, Quantity(1), None),
        (OrderEventKind.ACKNOWLEDGE, None, None),
        (OrderEventKind.SUBMIT, None, VENUE_ID),
    ],
)
def test_order_event_constructor_rejects_invalid_payloads(args: tuple[object, ...]) -> None:
    with pytest.raises(OrderStateError):
        event(*args)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "args",
    [
        ("bad-id", True, None, Quantity(0), None),
        (ORDER_ID, 1, None, Quantity(0), None),
        (ORDER_ID, True, None, "bad-quantity", None),
        (ORDER_ID, True, None, Quantity(0), "bad-venue-id"),
        (ORDER_ID, True, OrderStatus.SUBMITTED, Quantity(0), VENUE_ID),
        (ORDER_ID, True, OrderStatus.ACKNOWLEDGED, Quantity(0), None),
        (ORDER_ID, False, OrderStatus.ACKNOWLEDGED, Quantity(0), VENUE_ID),
    ],
)
def test_reconciliation_snapshot_rejects_incomplete_or_invalid_evidence(
    args: tuple[object, ...],
) -> None:
    with pytest.raises(OrderStateError):
        snapshot(*args)  # type: ignore[arg-type]


def test_invalid_transition_inputs_and_fill_amounts_fail_closed() -> None:
    with pytest.raises(OrderStateError, match="typed order state"):
        transition_order(cast(OrderState, None), event(OrderEventKind.SUBMIT))
    with pytest.raises(OrderStateError, match="typed order state"):
        transition_order(state_for(OrderStatus.PLANNED), cast(OrderEvent, None))
    with pytest.raises(OrderStateError, match="exceeds remaining"):
        transition_order(
            state_for(OrderStatus.PARTIALLY_FILLED),
            event(OrderEventKind.FILL, Quantity(4)),
        )
    with pytest.raises(OrderStateError, match="event quantity"):
        transition_order(
            state_for(OrderStatus.ACKNOWLEDGED),
            event(OrderEventKind.FILL, Quantity(1)),
        )


def test_reconciliation_rejects_wrong_inputs_status_and_fill_accounting() -> None:
    unknown = state_for(OrderStatus.UNKNOWN)
    with pytest.raises(OrderStateError, match="typed order"):
        reconcile_order(cast(OrderState, None), snapshot(ORDER_ID, False))
    with pytest.raises(OrderStateError, match="typed order"):
        reconcile_order(unknown, cast(VenueOrderSnapshot, None))
    with pytest.raises(OrderStateError, match="Only unknown"):
        reconcile_order(state_for(OrderStatus.ACKNOWLEDGED), snapshot(ORDER_ID, False))
    with pytest.raises(OrderStateError, match="exceeds requested"):
        reconcile_order(
            unknown,
            snapshot(ORDER_ID, True, OrderStatus.FILLED, Quantity(6), VENUE_ID),
        )
    with pytest.raises(OrderStateError, match="partial quantity"):
        reconcile_order(
            unknown,
            snapshot(ORDER_ID, True, OrderStatus.PARTIALLY_FILLED, Quantity(0), VENUE_ID),
        )
    with pytest.raises(OrderStateError, match="conflicts with filled"):
        reconcile_order(
            unknown,
            snapshot(ORDER_ID, True, OrderStatus.REJECTED, Quantity(1), VENUE_ID),
        )
    with pytest.raises(OrderStateError, match="leave quantity unfilled"):
        reconcile_order(
            unknown,
            snapshot(ORDER_ID, True, OrderStatus.CANCELLED, Quantity(5), VENUE_ID),
        )


@pytest.mark.parametrize("outcome", [OrderEventKind.CONFIRM_CANCEL, OrderEventKind.CANCEL_TIMEOUT])
def test_partial_fill_preserves_pending_cancellation(outcome: OrderEventKind) -> None:
    state = transition_order(
        state_for(OrderStatus.ACKNOWLEDGED), event(OrderEventKind.REQUEST_CANCEL)
    )
    fill = event(OrderEventKind.PARTIAL_FILL, Quantity(2))
    state = transition_order(state, fill)
    assert state.status is OrderStatus.CANCEL_REQUESTED
    resolved = transition_order(state, event(outcome))
    assert resolved.status is (
        OrderStatus.CANCELLED if outcome is OrderEventKind.CONFIRM_CANCEL else OrderStatus.UNKNOWN
    )
    assert resolved.filled_quantity == Quantity(2)
    assert transition_order(resolved, fill) is resolved


def test_duplicate_fill_is_idempotent_but_conflicting_identity_fails_closed() -> None:
    state = state_for(OrderStatus.ACKNOWLEDGED)
    first = event(OrderEventKind.PARTIAL_FILL, Quantity(2))
    state = transition_order(state, first)
    assert transition_order(state, first) is state
    with pytest.raises(OrderStateError, match="conflicting quantity"):
        transition_order(state, event(OrderEventKind.PARTIAL_FILL, Quantity(1)))
    final = OrderEvent(OrderEventKind.FILL, Quantity(3), fill_id=Identifier("fill:final"))
    state = transition_order(state, final)
    assert state.status is OrderStatus.FILLED
    assert transition_order(state, first) is state
    assert transition_order(state, final) is state


def test_reconciliation_preserves_fill_history_and_deduplication() -> None:
    fill = event(OrderEventKind.PARTIAL_FILL, Quantity(2))
    observed = transition_order(state_for(OrderStatus.ACKNOWLEDGED), fill)
    unknown = transition_order(observed, event(OrderEventKind.RECONCILIATION_MISMATCH))
    with pytest.raises(OrderStateError, match="decrease"):
        reconcile_order(
            unknown, snapshot(ORDER_ID, True, OrderStatus.ACKNOWLEDGED, Quantity(0), VENUE_ID)
        )
    with pytest.raises(OrderStateError, match="fill identities"):
        reconcile_order(
            unknown, snapshot(ORDER_ID, True, OrderStatus.PARTIALLY_FILLED, Quantity(2), VENUE_ID)
        )
    evidence = VenueOrderSnapshot(
        ORDER_ID, True, OrderStatus.PARTIALLY_FILLED, Quantity(2), VENUE_ID, observed.fills
    )
    resolved = reconcile_order(unknown, evidence)
    assert transition_order(resolved, fill) is resolved


@pytest.mark.parametrize(
    "status", [OrderStatus.CANCELLED, OrderStatus.EXPIRED, OrderStatus.REJECTED, OrderStatus.FILLED]
)
def test_terminal_discrepancy_stays_closed_until_consistent_evidence(status: OrderStatus) -> None:
    terminal = state_for(status)
    unresolved = transition_order(terminal, event(OrderEventKind.RECONCILIATION_MISMATCH))
    unresolved = reconcile_order(unresolved, snapshot(ORDER_ID, False))
    with pytest.raises(OrderStateError, match="terminal"):
        reconcile_order(
            unresolved, snapshot(ORDER_ID, True, OrderStatus.ACKNOWLEDGED, Quantity(0), VENUE_ID)
        )
    evidence = VenueOrderSnapshot(
        ORDER_ID, True, status, terminal.filled_quantity, VENUE_ID, terminal.fills
    )
    assert reconcile_order(unresolved, evidence).status is status


@pytest.mark.parametrize("fills", [[], (OrderFill(Identifier("f"), Quantity(1)),) * 2])
def test_fill_ledger_rejects_mutability_and_duplicate_identities(fills: object) -> None:
    with pytest.raises(OrderStateError):
        OrderState(ORDER_ID, Quantity(5), fills=cast(tuple[OrderFill, ...], fills))


def test_fill_and_snapshot_boundaries_require_typed_evidence() -> None:
    with pytest.raises(OrderStateError):
        OrderFill(Identifier("f"), Quantity(0))
    with pytest.raises(OrderStateError, match="fill identity"):
        OrderEvent(OrderEventKind.FILL, Quantity(5))
    with pytest.raises(OrderStateError, match="fill identity"):
        OrderEvent(OrderEventKind.SUBMIT, fill_id=Identifier("f"))
    with pytest.raises(OrderStateError, match="observed venue status"):
        VenueOrderSnapshot(
            ORDER_ID, True, cast(OrderStatus, "acknowledged"), venue_order_id=VENUE_ID
        )


def test_fractional_fills_accumulate_exactly_without_changing_requested_quantity() -> None:
    from decimal import Decimal, Inexact, localcontext

    state = state_for(OrderStatus.ACKNOWLEDGED)
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        state = transition_order(
            state,
            OrderEvent(
                OrderEventKind.PARTIAL_FILL,
                fill_quantity(Decimal("0.000000000000000001")),
                fill_id=Identifier("fraction-one"),
            ),
        )
        state = transition_order(
            state,
            OrderEvent(
                OrderEventKind.FILL,
                fill_quantity(Decimal("4.999999999999999999")),
                fill_id=Identifier("fraction-two"),
            ),
        )
    assert state.status is OrderStatus.FILLED
    assert state.filled_quantity == state.requested_quantity == Quantity(5)
    assert len(state.fills) == 2
