import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import pytest

from susqali.domain.values import Identifier, Price, Quantity
from susqali.execution.susq_orders import (
    IdempotencyKey,
    OrderAction,
    PlaceOrderCommand,
    PreparedHttpRequest,
    SusqOrderRequestError,
    _json_number,
    build_cancel_order_request,
    build_place_order_request,
)
from susqali.risk.portfolio import ContractSide

NOW = datetime(2026, 10, 1, 16, tzinfo=UTC)


def decoded(request: PreparedHttpRequest) -> dict[str, object]:
    assert request.body is not None
    return cast(dict[str, object], json.loads(request.body, parse_float=Decimal))


def command(**overrides: object) -> PlaceOrderCommand:
    values: dict[str, object] = {
        "idempotency_key": IdempotencyKey("intent:alpha:attempt-1"),
        "exchange_id": Identifier("12345"),
        "side": ContractSide.YES,
        "action": OrderAction.BUY,
        "quantity": Quantity(12),
        "limit_price": Price.from_string("0.425"),
        "tournament_id": Identifier("tournament:midterms"),
    }
    values.update(overrides)
    return PlaceOrderCommand(**values)  # type: ignore[arg-type]


def test_limit_request_has_documented_method_path_fields_and_exact_price() -> None:
    request = build_place_order_request(command(), now=NOW)
    assert request.method == "POST"
    assert request.path == "/orders"
    assert request.headers == (("Content-Type", "application/json"),)
    assert decoded(request) == {
        "idempotencyKey": "intent:alpha:attempt-1",
        "exchangeId": "12345",
        "side": "yes",
        "action": "buy",
        "quantity": 12,
        "price": Decimal("0.425000"),
        "tournamentId": "tournament:midterms",
    }


def test_market_request_omits_price_and_optional_context() -> None:
    request = build_place_order_request(
        command(limit_price=None, tournament_id=None, action=OrderAction.SELL), now=NOW
    )
    assert request.method == "POST"
    assert request.path == "/orders"
    assert decoded(request) == {
        "idempotencyKey": "intent:alpha:attempt-1",
        "exchangeId": "12345",
        "side": "yes",
        "action": "sell",
        "quantity": 12,
    }


def test_limit_expiration_is_utc_normalized_and_market_order_expiry_rejected() -> None:
    expiration = datetime(2026, 10, 2, 12, tzinfo=UTC)
    request = build_place_order_request(command(expiration_at=expiration), now=NOW)
    assert decoded(request)["expirationDate"] == "2026-10-02T12:00:00Z"
    with pytest.raises(SusqOrderRequestError, match="cannot specify an expiration"):
        command(limit_price=None, expiration_at=expiration)
    with pytest.raises(SusqOrderRequestError, match="later than request"):
        build_place_order_request(command(expiration_at=NOW), now=NOW)


def test_cancel_request_uses_order_identity_without_tournament_parameter() -> None:
    request = build_cancel_order_request(Identifier("1001"))
    assert request == PreparedHttpRequest("DELETE", "/orders/1001", (), None)
    assert build_cancel_order_request(Identifier("order:a/b")).path == "/orders/order%3Aa%2Fb"


@pytest.mark.parametrize(
    "factory",
    [
        lambda: IdempotencyKey(""),
        lambda: IdempotencyKey("bad key"),
        lambda: IdempotencyKey("a" * 256),
        lambda: command(idempotency_key="key"),
        lambda: command(exchange_id=Identifier("not-numeric")),
        lambda: command(quantity=Quantity(2_147_483_648)),
        lambda: command(limit_price=Price.from_string("0.423")),
        lambda: command(limit_price=Price.from_string("0")),
        lambda: command(action="buy"),
        lambda: command(side="yes"),
        lambda: command(tournament_id="midterms"),
        lambda: command(expiration_at=datetime(2026, 10, 2)),
        lambda: command(expiration_at="2026-10-02T12:00:00Z"),
    ],
)
def test_invalid_request_values_fail_closed(factory: object) -> None:
    with pytest.raises(SusqOrderRequestError):
        factory()  # type: ignore[operator]


def test_builder_and_prepared_request_validate_input_invariants() -> None:
    with pytest.raises(SusqOrderRequestError, match="validated place-order"):
        build_place_order_request(None, now=NOW)  # type: ignore[arg-type]
    with pytest.raises(SusqOrderRequestError, match="aware datetime"):
        build_place_order_request(command(), now=datetime(2026, 10, 1))
    with pytest.raises(SusqOrderRequestError, match="method or path"):
        PreparedHttpRequest("GET", "/orders", (), None)
    with pytest.raises(SusqOrderRequestError, match="JSON body and content type"):
        PreparedHttpRequest("POST", "/orders", (), None)
    with pytest.raises(SusqOrderRequestError, match="DELETE cancellation"):
        PreparedHttpRequest("DELETE", "/orders/1", (), b"{}")
    with pytest.raises(SusqOrderRequestError, match="validated order identifier"):
        build_cancel_order_request("1001")  # type: ignore[arg-type]
    with pytest.raises(SusqOrderRequestError, match="must be finite"):
        _json_number(Decimal("NaN"))
    with pytest.raises(SusqOrderRequestError, match="exact JSON"):
        _json_number("0.5")
