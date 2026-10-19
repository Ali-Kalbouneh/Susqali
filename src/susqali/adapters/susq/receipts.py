"""Privacy-minimized engine receipts. Parsing never sends or retries an order."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, localcontext

from susqali.adapters.susq.account import _id, _side
from susqali.adapters.susq.readonly import SusqContractError, _decimal, _identifier, _load, _obj
from susqali.domain.values import Identifier, utc
from susqali.execution.susq_orders import OrderAction, PlaceOrderCommand, build_place_order_request
from susqali.storage.source import exact_json


@dataclass(frozen=True, slots=True, repr=False)
class PlacementReceipt:
    order_id: int
    request_sha256: str
    admitted_quantity: int
    terminal_reason: str | None
    received_at: datetime
    response_sha256: str


def placement_request_digest(command: PlaceOrderCommand, *, prepared_at: datetime) -> str:
    request = build_place_order_request(command, now=prepared_at)
    assert request.body is not None
    return hashlib.sha256(request.body).hexdigest()


def _validate_plain_execution_economics(
    value: object, total_cost: Decimal, action: OrderAction
) -> None:
    """Accept an ordinary cash purchase, never collateral advances or redemption.

    The engine may emit ALL metadata even when no relationship was used. The
    observed optional redemptionCredit extension is supported only when zero.
    """
    if value is None:
        return
    item = _obj(value)
    required = {
        "fullNotionalCost",
        "effectiveEntryCost",
        "collateralSavings",
        "relationshipIds",
        "componentId",
        "guaranteedPayoutFloorAfter",
        "outstandingAdvanceAfter",
        "collateralRepayment",
        "netBuyingPowerImpact",
    }
    if (
        not required <= set(item) <= required | {"redemptionCredit"}
        or item["relationshipIds"] != []
        or item["componentId"] is not None
        or any(
            _decimal(item[key], nonnegative=True) != total_cost
            for key in ("fullNotionalCost", "effectiveEntryCost")
        )
        or _decimal(item["netBuyingPowerImpact"])
        != (total_cost if action is OrderAction.BUY else -total_cost)
        or any(
            _decimal(item[key], nonnegative=True) != 0
            for key in (
                "collateralSavings",
                "guaranteedPayoutFloorAfter",
                "outstandingAdvanceAfter",
                "collateralRepayment",
            )
        )
        or _decimal(item.get("redemptionCredit", 0), nonnegative=True) != 0
    ):
        raise SusqContractError("placement_receipt_relationship_economics_unsupported")


def parse_placement_receipt(
    raw: bytes,
    command: PlaceOrderCommand,
    *,
    prepared_at: datetime,
    request_sha256: str,
    received_at: datetime,
) -> PlacementReceipt:
    """Bind an engine response to the exact persisted request, then require REST scope proof.

    Identity correlation is supplied by the dispatcher, not inferred from a
    matching account order. Scope is confirmed by subsequent authoritative GETs.
    """
    received_at, prepared_at = utc(received_at), utc(prepared_at)
    if (
        command.action not in (OrderAction.BUY, OrderAction.SELL)
        or command.limit_price is None
        or command.tournament_id is None
        or received_at < prepared_at
        or request_sha256 != placement_request_digest(command, prepared_at=prepared_at)
    ):
        raise SusqContractError("placement_receipt_request_mismatch")
    root = _obj(_load(raw))
    if set(root) != {
        "orderId",
        "exchangeId",
        "open",
        "remainingQuantity",
        "action",
        "side",
        "price",
        "quantity",
        "terminalReasonCode",
        "quantityTraded",
        "totalCost",
        "fillPrice",
        "all",
    }:
        raise SusqContractError("placement_receipt_engine_fields_required")
    quantity = root["quantity"]
    if (
        type(quantity) is not int
        or not 0 < quantity <= command.quantity.units
        or _identifier(root["exchangeId"]) != command.exchange_id
        or root["action"] != command.action.value
        or _side(root["side"]) != command.side.value
        or _decimal(root["price"], probability=True) != command.limit_price.decimal()
        or type(root["open"]) is not bool
        or root["terminalReasonCode"] not in (None, "SelfTradePrevented")
    ):
        raise SusqContractError("placement_receipt_canonical_mismatch_or_unsupported")
    remaining = _decimal(root["remainingQuantity"], nonnegative=True)
    traded = _decimal(root["quantityTraded"], nonnegative=True)
    # Check individually without inheriting caller Decimal rounding.
    with localcontext(Context(prec=80)):
        if remaining > quantity or traded > quantity or remaining > Decimal(quantity) - traded:
            raise SusqContractError("placement_receipt_quantity_conflict")
    total_cost = _decimal(root["totalCost"], nonnegative=True)
    _validate_plain_execution_economics(root["all"], total_cost, command.action)
    if root["fillPrice"] is not None:
        _decimal(root["fillPrice"], probability=True)
    if (
        (traded == 0) != (root["fillPrice"] is None)
        or (root["open"] and remaining == 0)
        or (root["open"] and root["terminalReasonCode"] is not None)
    ):
        raise SusqContractError("placement_receipt_fill_conflict")
    return PlacementReceipt(
        _id(root["orderId"]),
        request_sha256,
        quantity,
        root["terminalReasonCode"],
        received_at,
        hashlib.sha256(exact_json(root).encode()).hexdigest(),
    )


@dataclass(frozen=True, slots=True, repr=False)
class CancellationReceipt:
    order_id: int
    tournament_id: str
    received_at: datetime


def parse_cancellation_receipt(
    raw: bytes,
    *,
    order_id: int,
    tournament_id: str,
    received_at: datetime,
) -> CancellationReceipt:
    root = _obj(_load(raw))
    if (
        not isinstance(tournament_id, str)
        or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", tournament_id) is None
        or set(root) != {"orderId", "tournamentId", "message"}
        or _id(root["orderId"]) != _id(order_id)
        or root["tournamentId"] != tournament_id
        or not isinstance(root["message"], str)
        or len(root["message"]) > 4096
    ):
        raise SusqContractError("cancellation_receipt_mismatch")
    # The message may contain private content and is deliberately discarded.
    Identifier(tournament_id)
    return CancellationReceipt(order_id, tournament_id, utc(received_at))
