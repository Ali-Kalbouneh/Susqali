"""Repeated scoped expired-filter membership; absence never proves terminal state."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.account import ReadOrder, parse_history
from susqali.adapters.susq.order_reads import OrderReadWitness
from susqali.adapters.susq.readonly import SusqContractError
from susqali.domain.values import utc


@runtime_checkable
class ExpiryReader(Protocol):
    def get_expired_orders(
        self, tournament_id: str, exchange_id: str, *, cursor: str | None = None
    ) -> PublicResponse: ...


@dataclass(frozen=True, slots=True, repr=False)
class ExpiryWitness:
    order: ReadOrder
    projection_sequence: int
    checked_at: datetime


def read_expiry_witness(
    reader: ExpiryReader,
    witness: OrderReadWitness,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ExpiryWitness | None:
    order = witness.order
    if order.tournament_id is None or order.expires_at is None or order.expires_at > utc(clock()):
        raise SusqContractError("expiry_request_invalid")
    started = time.monotonic()
    observations = []
    sequences = []
    for _ in range(2):
        cursor = None
        cursors: set[str] = set()
        ids: set[int] = set()
        matched = None
        sequence = None
        for _ in range(50):
            if time.monotonic() - started > 30:
                raise SusqContractError("expiry_read_budget_exceeded")
            response = reader.get_expired_orders(
                order.tournament_id, order.exchange_id.value, cursor=cursor
            )
            if response.status != 200:
                raise SusqContractError("expiry_read_unavailable")
            page = parse_history(
                response.body, "orders", expected_tournament_id=order.tournament_id
            )
            if not page.coverage_complete or page.projection_sequence is None:
                raise SusqContractError("expiry_history_incomplete")
            if sequence is None:
                sequence = page.projection_sequence
            elif page.projection_sequence != sequence:
                raise SusqContractError("expiry_history_changed")
            for row in page.rows:
                if (
                    not isinstance(row, ReadOrder)
                    or row.exchange_id != order.exchange_id
                    or row.order_id in ids
                ):
                    raise SusqContractError("expiry_history_conflict")
                ids.add(row.order_id)
                if row.order_id == order.order_id:
                    matched = row
            if page.cursor is None:
                break
            if page.cursor in cursors:
                raise SusqContractError("expiry_cursor_cycle")
            cursors.add(page.cursor)
            cursor = page.cursor
        else:
            raise SusqContractError("expiry_page_budget_exceeded")
        observations.append(matched)
        assert sequence is not None
        sequences.append(sequence)
    checked = utc(clock())
    if (
        time.monotonic() - started > 30
        or observations[0] != observations[1]
        or sequences[1] < sequences[0]
        or sequences[0] < witness.projection_sequence
        or checked < witness.checked_at
    ):
        raise SusqContractError("expiry_witness_not_stable")
    if observations[0] is None:
        return None
    if observations[0] != order:
        raise SusqContractError("expiry_order_changed")
    return ExpiryWitness(order, sequences[1], checked)
