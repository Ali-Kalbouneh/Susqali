import json
from dataclasses import dataclass
from decimal import Decimal

from susqali.domain.values import Identifier, Quantity
from susqali.execution.orders import (
    OrderEvent,
    OrderEventKind,
    OrderFill,
    OrderState,
    OrderStatus,
    VenueOrderSnapshot,
    reconcile_order,
    transition_order,
)
from susqali.execution.susq_orders import (
    IdempotencyKey,
    OrderAction,
    PlaceOrderCommand,
    PreparedHttpRequest,
    build_cancel_order_request,
    build_place_order_request,
)
from susqali.risk.portfolio import ContractSide


@dataclass(frozen=True, slots=True)
class FakeResponse:
    status: int
    payload: dict[str, object]


class FakeOrderServer:
    """Behavior-only model; responses are not a complete API schema fixture."""

    def __init__(self) -> None:
        self.requests_by_key: dict[str, tuple[bytes, FakeResponse]] = {}
        self.open_orders: set[str] = set()
        self.next_order = 1001
        self.lose_first_confirmation = True
        self.cancel_fill_race = False

    def lookup(self, key: str) -> FakeResponse:
        """Model authoritative lookup before any uncertain submission retry."""
        return self.requests_by_key[key][1]

    def handle(self, request: PreparedHttpRequest) -> FakeResponse:
        if request.method == "POST" and request.path == "/orders":
            assert request.body is not None
            body = request.body
            payload = json.loads(body, parse_float=Decimal)
            key = str(payload["idempotencyKey"])
            previous = self.requests_by_key.get(key)
            if previous is not None:
                if previous[0] != body:
                    return FakeResponse(409, {"error": {"code": "CONFLICT"}})
                return previous[1]
            order_id = str(self.next_order)
            self.next_order += 1
            self.open_orders.add(order_id)
            accepted = FakeResponse(200, {"orderId": order_id, "open": True})
            self.requests_by_key[key] = (body, accepted)
            if self.lose_first_confirmation:
                self.lose_first_confirmation = False
                return FakeResponse(502, {"error": {"code": "ORDER_STATUS_UNKNOWN"}})
            return accepted
        if request.method == "DELETE" and request.path.startswith("/orders/"):
            order_id = request.path.removeprefix("/orders/")
            if self.cancel_fill_race and order_id in self.open_orders:
                self.cancel_fill_race = False
                self.open_orders.remove(order_id)
                return FakeResponse(409, {"error": {"code": "CONFLICT"}})
            if order_id not in self.open_orders:
                return FakeResponse(409, {"error": {"code": "CONFLICT"}})
            self.open_orders.remove(order_id)
            return FakeResponse(200, {"orderId": order_id, "message": "Order cancelled"})
        return FakeResponse(404, {"error": {"code": "NOT_FOUND"}})


def prepared_place() -> PreparedHttpRequest:
    command = PlaceOrderCommand(
        IdempotencyKey("intent:golden:placement-01"),
        Identifier("12345"),
        ContractSide.YES,
        OrderAction.BUY,
        Quantity(3),
    )
    from datetime import UTC, datetime

    return build_place_order_request(command, now=datetime(2026, 10, 1, tzinfo=UTC))


def test_identical_key_and_payload_replays_accepted_result_after_uncertain_response() -> None:
    server = FakeOrderServer()
    request = prepared_place()
    first = server.handle(request)
    observed = server.lookup("intent:golden:placement-01")
    assert observed.payload["orderId"] == "1001"
    retry = server.handle(request)
    assert first == FakeResponse(502, {"error": {"code": "ORDER_STATUS_UNKNOWN"}})
    assert retry == FakeResponse(200, {"orderId": "1001", "open": True})
    assert server.next_order == 1002
    assert server.open_orders == {"1001"}


def test_changed_payload_under_same_key_conflicts_without_second_order() -> None:
    server = FakeOrderServer()
    original = prepared_place()
    server.handle(original)
    assert original.body is not None
    changed_body = original.body.replace(b'"quantity":3', b'"quantity":4')
    changed = PreparedHttpRequest(original.method, original.path, original.headers, changed_body)
    assert server.handle(changed).status == 409
    assert server.next_order == 1002
    assert server.open_orders == {"1001"}


def test_cancel_fill_race_requires_reconciliation_of_order_and_fills() -> None:
    server = FakeOrderServer()
    response = server.handle(prepared_place())
    assert response.status == 502
    accepted = server.lookup("intent:golden:placement-01")
    order_id = Identifier(str(accepted.payload["orderId"]))
    state = OrderState(Identifier("intent:golden:placement-01"), Quantity(3))
    state = transition_order(state, OrderEvent(OrderEventKind.APPROVE_RISK))
    state = transition_order(state, OrderEvent(OrderEventKind.SUBMIT))
    state = transition_order(state, OrderEvent(OrderEventKind.SUBMIT_TIMEOUT))
    state = reconcile_order(
        state,
        VenueOrderSnapshot(state.order_id, True, OrderStatus.ACKNOWLEDGED, venue_order_id=order_id),
    )
    state = transition_order(state, OrderEvent(OrderEventKind.REQUEST_CANCEL))

    server.cancel_fill_race = True
    cancellation = server.handle(build_cancel_order_request(order_id))
    assert cancellation.status == 409
    state = transition_order(state, OrderEvent(OrderEventKind.RECONCILIATION_MISMATCH))
    assert state.status is OrderStatus.RECONCILIATION_REQUIRED
    resolved = reconcile_order(
        state,
        VenueOrderSnapshot(
            state.order_id,
            True,
            OrderStatus.FILLED,
            Quantity(3),
            order_id,
            (OrderFill(Identifier("fill:race"), Quantity(3)),),
        ),
    )
    assert resolved.status is OrderStatus.FILLED
    assert resolved.filled_quantity == Quantity(3)


def test_cancel_success_and_repeat_conflict_are_distinct() -> None:
    server = FakeOrderServer()
    request = prepared_place()
    server.lose_first_confirmation = False
    order_id = Identifier(str(server.handle(request).payload["orderId"]))
    cancel = build_cancel_order_request(order_id)
    assert server.handle(cancel).status == 200
    assert server.handle(cancel).status == 409
