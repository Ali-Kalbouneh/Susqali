"""Pure Susquehanna order request construction, with no credentials or transport."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from urllib.parse import quote

from susqali.domain.values import Identifier, Price, Quantity
from susqali.risk.portfolio import ContractSide

MAX_SUSQ_ORDER_QUANTITY = 2_147_483_647
SUSQ_LIMIT_TICK = 5_000


class SusqOrderRequestError(ValueError):
    """Invalid Susquehanna request parameters; messages omit private data."""


class OrderAction(StrEnum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True, slots=True)
class IdempotencyKey:
    value: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.value, str)
            or not 1 <= len(self.value) <= 255
            or any(ord(char) < 33 or ord(char) > 126 for char in self.value)
        ):
            raise SusqOrderRequestError("Idempotency key must be 1-255 printable ASCII characters")


@dataclass(frozen=True, slots=True)
class PlaceOrderCommand:
    idempotency_key: IdempotencyKey
    exchange_id: Identifier
    side: ContractSide
    action: OrderAction
    quantity: Quantity
    limit_price: Price | None = None
    expiration_at: datetime | None = None
    tournament_id: Identifier | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.idempotency_key, IdempotencyKey):
            raise SusqOrderRequestError("A validated idempotency key is required")
        if not isinstance(self.exchange_id, Identifier) or not self.exchange_id.value.isdecimal():
            raise SusqOrderRequestError("Exchange ID must be a numeric string")
        if not isinstance(self.side, ContractSide) or not isinstance(self.action, OrderAction):
            raise SusqOrderRequestError("Order side and action must be typed")
        if not isinstance(self.quantity, Quantity) or not (
            1 <= self.quantity.units <= MAX_SUSQ_ORDER_QUANTITY
        ):
            raise SusqOrderRequestError("Order quantity is outside the documented range")
        if self.limit_price is not None and (
            not isinstance(self.limit_price, Price)
            or not SUSQ_LIMIT_TICK <= self.limit_price.ticks <= 1_000_000 - SUSQ_LIMIT_TICK
            or self.limit_price.ticks % SUSQ_LIMIT_TICK != 0
        ):
            raise SusqOrderRequestError("Limit price must use the documented 0.005 tick")
        if self.expiration_at is not None:
            if not isinstance(self.expiration_at, datetime):
                raise SusqOrderRequestError("Expiration must be a datetime")
            if self.expiration_at.tzinfo is None or self.expiration_at.utcoffset() is None:
                raise SusqOrderRequestError("Expiration must include a timezone")
            if self.limit_price is None:
                raise SusqOrderRequestError("Market orders cannot specify an expiration")
            object.__setattr__(self, "expiration_at", self.expiration_at.astimezone(UTC))
        if self.tournament_id is not None and not isinstance(self.tournament_id, Identifier):
            raise SusqOrderRequestError("Tournament ID must be validated")


JsonScalar = str | int | Decimal


@dataclass(frozen=True, slots=True)
class PreparedHttpRequest:
    """Inspectable wire-ready request bytes; intentionally has no auth headers."""

    method: str
    path: str
    headers: tuple[tuple[str, str], ...]
    body: bytes | None

    def __post_init__(self) -> None:
        if self.method not in ("POST", "DELETE") or not self.path.startswith("/"):
            raise SusqOrderRequestError("Prepared order request has an invalid method or path")
        if self.method == "POST" and (
            self.headers != (("Content-Type", "application/json"),) or self.body is None
        ):
            raise SusqOrderRequestError("POST order request requires a JSON body and content type")
        if self.method == "DELETE" and (self.headers or self.body is not None):
            raise SusqOrderRequestError("DELETE cancellation must not include a request body")


def _json_number(value: JsonScalar) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise SusqOrderRequestError("JSON numeric value must be finite")
        return format(value, "f")
    if type(value) is int:
        return str(value)
    raise SusqOrderRequestError("Expected an exact JSON integer or Decimal")


def _encode_json(fields: tuple[tuple[str, JsonScalar], ...]) -> bytes:
    members: list[str] = []
    for key, value in fields:
        encoded_key = json.dumps(key, ensure_ascii=True, separators=(",", ":"))
        if isinstance(value, str):
            encoded_value = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        else:
            encoded_value = _json_number(value)
        members.append(f"{encoded_key}:{encoded_value}")
    return ("{" + ",".join(members) + "}").encode("utf-8")


def build_place_order_request(command: PlaceOrderCommand, *, now: datetime) -> PreparedHttpRequest:
    """Build the documented POST /orders request without sending it."""
    if not isinstance(command, PlaceOrderCommand):
        raise SusqOrderRequestError("Expected a validated place-order command")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise SusqOrderRequestError("Request clock must be an aware datetime")
    if command.expiration_at is not None and command.expiration_at <= now.astimezone(UTC):
        raise SusqOrderRequestError("Expiration must be later than request time")
    fields: list[tuple[str, JsonScalar]] = [
        ("idempotencyKey", command.idempotency_key.value),
        ("exchangeId", command.exchange_id.value),
        ("side", command.side.value),
        ("action", command.action.value),
        ("quantity", command.quantity.units),
    ]
    if command.limit_price is not None:
        fields.append(("price", command.limit_price.decimal()))
    if command.expiration_at is not None:
        fields.append(("expirationDate", command.expiration_at.isoformat().replace("+00:00", "Z")))
    if command.tournament_id is not None:
        fields.append(("tournamentId", command.tournament_id.value))
    return PreparedHttpRequest(
        "POST", "/orders", (("Content-Type", "application/json"),), _encode_json(tuple(fields))
    )


def build_cancel_order_request(order_id: Identifier) -> PreparedHttpRequest:
    """Build documented DELETE /orders/{id}; the order ID scopes its tournament."""
    if not isinstance(order_id, Identifier):
        raise SusqOrderRequestError("Expected a validated order identifier")
    return PreparedHttpRequest(
        "DELETE",
        f"/orders/{quote(order_id.value, safe='')}",
        (),
        None,
    )
