"""Exact, privacy-minimized tournament cash and order/fill history projections."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Context, Decimal, localcontext
from typing import Literal

from susqali.adapters.susq.readonly import (
    SusqContractError,
    _decimal,
    _identifier,
    _load,
    _obj,
    _optional_decimal,
    _required_text,
)
from susqali.domain.values import Identifier, utc


def _time(value: object) -> datetime:
    try:
        return utc(datetime.fromisoformat(_required_text(value).replace("Z", "+00:00")))
    except ValueError:
        raise SusqContractError("invalid_account_time") from None


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise SusqContractError("invalid_history_id")
    return value


def _side(value: object) -> str:
    if value not in ("yes", "no"):
        raise SusqContractError("invalid_history_side")
    return str(value)


@dataclass(frozen=True, slots=True, repr=False)
class TournamentCash:
    tournament_id: str
    slug: str
    initial_balance: Decimal
    cash: Decimal
    active_member: bool
    enrolled: bool
    status: str


def parse_cash(raw: bytes, slug: str) -> TournamentCash:
    data = _obj(_load(raw))
    expected = {
        "id",
        "slug",
        "name",
        "description",
        "status",
        "startDate",
        "endDate",
        "initialBalance",
        "currencyName",
        "memberCount",
        "marketCount",
        "myBalance",
        "isPendingEnrolment",
    }
    if set(data) != expected or data["slug"] != slug:
        raise SusqContractError("invalid_tournament_cash_scope")
    identifier = _required_text(data["id"])
    if re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", identifier) is None:
        raise SusqContractError("invalid_tournament_id")
    if type(data["isPendingEnrolment"]) is not bool:
        raise SusqContractError("invalid_membership")
    return TournamentCash(
        identifier,
        slug,
        _decimal(data["initialBalance"], nonnegative=True),
        _decimal(data["myBalance"], nonnegative=True),
        data["status"] == "active" and data["isPendingEnrolment"] is False,
        data["isPendingEnrolment"] is False,
        _required_text(data["status"]),
    )


@dataclass(frozen=True, slots=True, repr=False)
class ReadOrder:
    order_id: int
    exchange_id: Identifier
    side: str
    action: str
    reported_quantity: Decimal
    price: Decimal | None
    open: bool
    created_at: datetime
    expires_at: datetime | None
    tournament_id: str | None
    terminal_reason: str | None = None
    terminal_filled: Decimal | None = None


def _order(value: object) -> ReadOrder:
    item = _obj(value)
    required = {
        "id",
        "exchangeId",
        "side",
        "action",
        "quantity",
        "priceLimit",
        "open",
        "createdAt",
        "expirationDate",
        "tournamentId",
    }
    # Old durable witnesses omit the added terminal metadata. Current live
    # responses include both fields; retain explicit terminal evidence for
    # scoped recovery, which still requires complete authoritative fills.
    if set(item) not in (required, required | {"quantityFilled", "terminalReasonCode"}):
        raise SusqContractError("invalid_order_fields")
    quantity = _decimal(item["quantity"], nonnegative=True)
    if quantity == 0 or type(item["open"]) is not bool or item["action"] not in ("buy", "sell"):
        raise SusqContractError("invalid_order_state")
    filled = None
    reason = None
    if "quantityFilled" in item:
        filled = _optional_decimal(item["quantityFilled"], nonnegative=True)
        reason = item["terminalReasonCode"]
        if (
            (filled is not None and filled > quantity)
            or (
                reason is not None
                and (not isinstance(reason, str) or not reason or len(reason) > 256)
            )
            or (item["open"] and (filled is not None or reason is not None))
        ):
            raise SusqContractError("invalid_order_terminal_metadata")
    scope = item["tournamentId"]
    if scope is not None and (
        not isinstance(scope, str)
        or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", scope) is None
    ):
        raise SusqContractError("invalid_order_scope")
    return ReadOrder(
        _id(item["id"]),
        _identifier(item["exchangeId"]),
        _side(item["side"]),
        str(item["action"]),
        quantity,
        _optional_decimal(item["priceLimit"], probability=True),
        item["open"],
        _time(item["createdAt"]),
        _time(item["expirationDate"]) if item["expirationDate"] is not None else None,
        scope,
        str(reason) if reason is not None else None,
        filled if reason is not None else None,
    )


@dataclass(frozen=True, slots=True, repr=False)
class ReadFill:
    """REST fill normalized to the canonical YES price basis."""

    fill_id: int
    order_id: int | None
    exchange_id: Identifier
    market_id: Identifier
    price: Decimal | None
    signed_quantity: Decimal
    side: str
    filled_at: datetime


def _fill(value: object) -> ReadFill:
    item = _obj(value)
    if set(item) != {
        "id",
        "orderId",
        "exchangeId",
        "marketId",
        "price",
        "quantity",
        "side",
        "filledAt",
    }:
        raise SusqContractError("invalid_fill_fields")
    quantity, side = _decimal(item["quantity"]), _side(item["side"])
    if quantity == 0 or (quantity > 0) != (side == "yes"):
        raise SusqContractError("invalid_fill_sign")
    price = _optional_decimal(item["price"], probability=True)
    if side == "no" and price is not None:
        with localcontext(Context(prec=80)):
            price = Decimal(1) - price
    return ReadFill(
        _id(item["id"]),
        _id(item["orderId"]) if item["orderId"] is not None else None,
        _identifier(item["exchangeId"]),
        _identifier(item["marketId"]),
        price,
        quantity,
        side,
        _time(item["filledAt"]),
    )


@dataclass(frozen=True, slots=True, repr=False)
class HistoryPage:
    rows: tuple[ReadOrder | ReadFill, ...] = field(repr=False)
    cursor: str | None
    projection_sequence: int | None
    coverage_complete: bool


def parse_history(
    raw: bytes, kind: Literal["orders", "fills"], *, expected_tournament_id: str | None = None
) -> HistoryPage:
    root = _obj(_load(raw))
    if kind not in ("orders", "fills") or set(root) not in (
        {"data", "pagination"},
        {"data", "pagination", "coverage"},
    ):
        raise SusqContractError("invalid_history_fields")
    rows, pagination = root["data"], _obj(root["pagination"])
    if (
        not isinstance(rows, list)
        or len(rows) > 200
        or set(pagination) != {"limit", "hasMore", "nextCursor"}
        or type(pagination["limit"]) is not int
        or not 1 <= pagination["limit"] <= 200
        or type(pagination["hasMore"]) is not bool
    ):
        raise SusqContractError("invalid_history_pagination")
    cursor = pagination["nextCursor"]
    if (
        cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048)
    ) or pagination["hasMore"] != (cursor is not None):
        raise SusqContractError("invalid_history_cursor")
    sequence = None
    complete = False
    if "coverage" in root:
        coverage = _obj(root["coverage"])
        sequence = coverage.get("projectedThroughSequence")
        if (
            set(coverage) != {"complete", "projectedThroughSequence"}
            or type(coverage["complete"]) is not bool
            or (sequence is not None and (type(sequence) is not int or not 0 <= sequence < 2**63))
        ):
            raise SusqContractError("invalid_history_coverage")
        complete = coverage["complete"] is True
    parsed = tuple(_order(row) if kind == "orders" else _fill(row) for row in rows)
    if expected_tournament_id is not None and (
        re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", expected_tournament_id) is None
        or any(
            isinstance(row, ReadOrder) and row.tournament_id != expected_tournament_id
            for row in parsed
        )
    ):
        raise SusqContractError("history_order_scope_mismatch")
    identifiers = [row.order_id if isinstance(row, ReadOrder) else row.fill_id for row in parsed]
    if len(set(identifiers)) != len(identifiers):
        raise SusqContractError("duplicate_history_id")
    return HistoryPage(parsed, cursor, sequence if isinstance(sequence, int) else None, complete)
