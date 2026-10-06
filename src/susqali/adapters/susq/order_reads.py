"""Scoped complete order witnesses, without inference of terminal reason or intent."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Context, Decimal, localcontext
from typing import Protocol

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.account import ReadOrder, _id, _order, _side, _time
from susqali.adapters.susq.readonly import (
    SusqContractError,
    _decimal,
    _identifier,
    _load,
    _obj,
    _optional_decimal,
)
from susqali.domain.values import Identifier


@dataclass(frozen=True, slots=True, repr=False)
class OrderFillRecord:
    fill_id: int
    price: Decimal | None
    signed_quantity: Decimal
    side: str
    filled_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class OrderFillPage:
    order_id: int
    exchange_id: Identifier
    tournament_id: str
    fills: tuple[OrderFillRecord, ...]
    cursor: str | None
    projection_sequence: int
    signed_total: Decimal
    average_price: Decimal | None


@dataclass(frozen=True, slots=True, repr=False)
class OrderReadWitness:
    """Verified order history with fill prices normalized to the YES basis.

    The order-specific REST endpoint uses side-relative prices, unlike the
    portfolio/realtime fill feeds. Normalize only at this live reader boundary;
    durable witnesses already use the canonical YES basis.
    """

    order: ReadOrder
    fills: tuple[OrderFillRecord, ...]
    signed_total: Decimal
    average_price: Decimal | None
    projection_sequence: int
    checked_at: datetime


def _scope(scope: object, expected: str) -> None:
    if (
        not isinstance(expected, str)
        or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", expected) is None
        or scope != expected
    ):
        raise SusqContractError("order_read_scope_mismatch")


def parse_order_detail(raw: bytes, *, order_id: int, tournament_id: str) -> ReadOrder:
    result = _order(_load(raw))
    if result.order_id != _id(order_id):
        raise SusqContractError("order_read_identity_mismatch")
    _scope(result.tournament_id, tournament_id)
    return result


def parse_order_fills(raw: bytes, *, order_id: int, tournament_id: str) -> OrderFillPage:
    root = _obj(_load(raw))
    if set(root) != {
        "orderId",
        "exchangeId",
        "tournamentId",
        "data",
        "pagination",
        "coverage",
        "totalQuantityFilled",
        "avgFillPrice",
    }:
        raise SusqContractError("invalid_order_fill_fields")
    if _id(root["orderId"]) != _id(order_id):
        raise SusqContractError("order_read_identity_mismatch")
    _scope(root["tournamentId"], tournament_id)
    pagination, coverage = _obj(root["pagination"]), _obj(root["coverage"])
    rows = root["data"]
    if (
        not isinstance(rows, list)
        or len(rows) > 200
        or set(pagination) != {"limit", "hasMore", "nextCursor"}
        or type(pagination["limit"]) is not int
        or not 1 <= pagination["limit"] <= 200
        or len(rows) > pagination["limit"]
        or type(pagination["hasMore"]) is not bool
    ):
        raise SusqContractError("invalid_order_fill_pagination")
    cursor = pagination["nextCursor"]
    if (
        cursor is not None
        and (
            not isinstance(cursor, str)
            or not 1 <= len(cursor) <= 2048
            or any(ord(c) < 32 or ord(c) > 126 for c in cursor)
        )
    ) or pagination["hasMore"] != (cursor is not None):
        raise SusqContractError("invalid_order_fill_cursor")
    sequence = coverage.get("projectedThroughSequence")
    if (
        set(coverage) != {"complete", "projectedThroughSequence"}
        or coverage["complete"] is not True
        or type(sequence) is not int
        or not 0 <= sequence < 2**63
    ):
        raise SusqContractError("incomplete_order_fill_coverage")
    total = _decimal(root["totalQuantityFilled"])
    average = _optional_decimal(root["avgFillPrice"], probability=True)
    if (total == 0) != (average is None):
        raise SusqContractError("invalid_order_fill_totals")
    parsed = []
    for row in rows:
        item = _obj(row)
        if set(item) != {"id", "price", "quantity", "side", "filledAt"}:
            raise SusqContractError("invalid_order_fill_row")
        quantity, side = _decimal(item["quantity"]), _side(item["side"])
        if quantity == 0 or (quantity > 0) != (side == "yes") or (quantity > 0) != (total > 0):
            raise SusqContractError("invalid_order_fill_sign")
        parsed.append(
            OrderFillRecord(
                _id(item["id"]),
                _optional_decimal(item["price"], probability=True),
                quantity,
                side,
                _time(item["filledAt"]),
            )
        )
    if len({f.fill_id for f in parsed}) != len(parsed):
        raise SusqContractError("duplicate_order_fill_id")
    return OrderFillPage(
        order_id,
        _identifier(root["exchangeId"]),
        tournament_id,
        tuple(parsed),
        cursor,
        sequence,
        total,
        average,
    )


class OrderReader(Protocol):
    def get_order(
        self, order_id: int, *, fills: bool = False, cursor: str | None = None
    ) -> PublicResponse: ...


def _body(response: PublicResponse) -> bytes:
    if response.status != 200:
        # Absence, transient errors and private error bodies cannot resolve UNKNOWN.
        raise SusqContractError("order_read_unavailable")
    return response.body


def read_order_witness(
    reader: OrderReader,
    *,
    order_id: int,
    tournament_id: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> OrderReadWitness:
    """Bracket a complete fill history with unchanged scoped order details.

    The witness is diagnostic. It has no original command, cancellation witness,
    account proof or authority to resolve an execution state on its own.
    """
    _id(order_id)
    _scope(tournament_id, tournament_id)
    started = time.monotonic()
    before = parse_order_detail(
        _body(reader.get_order(order_id)), order_id=order_id, tournament_id=tournament_id
    )
    first = None
    cursor = None
    cursors: set[str] = set()
    records: dict[int, OrderFillRecord] = {}
    for _ in range(50):
        if time.monotonic() - started > 30:
            raise SusqContractError("order_read_not_stable")
        page = parse_order_fills(
            _body(reader.get_order(order_id, fills=True, cursor=cursor)),
            order_id=order_id,
            tournament_id=tournament_id,
        )
        if page.exchange_id != before.exchange_id:
            raise SusqContractError("order_fill_exchange_mismatch")
        if first is None:
            first = page
        elif (
            page.projection_sequence != first.projection_sequence
            or page.signed_total != first.signed_total
            or page.average_price != first.average_price
        ):
            raise SusqContractError("order_fill_history_changed")
        for fill in page.fills:
            if (
                fill.fill_id in records
                or fill.side != before.side
                or fill.filled_at < before.created_at
                or fill.filled_at > clock()
            ):
                raise SusqContractError("order_fill_history_conflict")
            records[fill.fill_id] = fill
        if page.cursor is None:
            break
        if page.cursor in cursors:
            raise SusqContractError("order_fill_cursor_cycle")
        cursors.add(page.cursor)
        cursor = page.cursor
    else:
        raise SusqContractError("order_fill_page_budget_exceeded")
    after = parse_order_detail(
        _body(reader.get_order(order_id)), order_id=order_id, tournament_id=tournament_id
    )
    if before != after or time.monotonic() - started > 30:
        raise SusqContractError("order_read_not_stable")
    assert first is not None
    repeated = parse_order_fills(
        _body(reader.get_order(order_id, fills=True)),
        order_id=order_id,
        tournament_id=tournament_id,
    )
    if (
        repeated.exchange_id != first.exchange_id
        or repeated.fills != first.fills
        or repeated.cursor != first.cursor
        or repeated.signed_total != first.signed_total
        or repeated.average_price != first.average_price
        or repeated.projection_sequence < first.projection_sequence
        or time.monotonic() - started > 30
    ):
        raise SusqContractError("order_fill_history_changed")
    with localcontext(Context(prec=80)):
        total = sum((f.signed_quantity for f in records.values()), Decimal(0))
        if total != first.signed_total or any(f.price is None for f in records.values()):
            raise SusqContractError("order_fill_total_mismatch")
        weighted = sum(
            (f.signed_quantity * f.price for f in records.values() if f.price is not None),
            Decimal(0),
        )
        if total != 0:
            assert first.average_price is not None
            if weighted != total * first.average_price:
                raise SusqContractError("order_fill_average_mismatch")
        normalized = tuple(sorted(records.values(), key=lambda f: f.fill_id))
        average = first.average_price
        if before.side == "no":
            normalized = tuple(
                replace(fill, price=Decimal(1) - fill.price)
                for fill in normalized
                if fill.price is not None
            )
            average = Decimal(1) - average if average is not None else None
    return OrderReadWitness(
        before,
        normalized,
        total,
        average,
        repeated.projection_sequence,
        clock(),
    )
