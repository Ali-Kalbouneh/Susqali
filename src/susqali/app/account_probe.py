"""Bracketed tournament-scoped account diagnostic without persistence or trading."""

import time
from typing import Literal, Protocol

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.account import (
    HistoryPage,
    ReadFill,
    ReadOrder,
    parse_cash,
    parse_history,
)
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.adapters.susq.readonly import SusqContractError, parse_tournament_positions


class AccountReader(Protocol):
    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse: ...


def _body(response: PublicResponse) -> bytes:
    if response.status != 200:
        raise PublicReadError("account_read_unavailable")
    return response.body


def _history(
    reader: AccountReader, slug: str, tournament_id: str, kind: Literal["orders", "fills"]
) -> HistoryPage:
    rows: list[ReadOrder | ReadFill] = []
    cursors: set[str] = set()
    cursor = None
    first: HistoryPage | None = None
    for _ in range(50):
        endpoint = TournamentEndpoint.ORDERS if kind == "orders" else TournamentEndpoint.FILLS
        page = parse_history(
            _body(
                reader.get(
                    endpoint,
                    slug,
                    cursor=cursor,
                    tournament_id=tournament_id if kind == "orders" else None,
                )
            ),
            kind,
        )
        if not page.coverage_complete or page.projection_sequence is None:
            raise SusqContractError("history_projection_unverified")
        if first is None:
            first = page
        elif page.projection_sequence != first.projection_sequence:
            raise SusqContractError("history_projection_changed")
        rows.extend(page.rows)
        if page.cursor is None:
            ids = [r.order_id if isinstance(r, ReadOrder) else r.fill_id for r in rows]
            if len(set(ids)) != len(ids):
                raise SusqContractError("duplicate_history_id")
            return HistoryPage(tuple(rows), None, page.projection_sequence, True)
        if page.cursor in cursors:
            raise SusqContractError("history_cursor_cycle")
        cursor = page.cursor
        cursors.add(cursor)
    raise SusqContractError("history_page_limit_exceeded")


def probe_account(reader: AccountReader, *, slug: str = "midterm-elections") -> dict[str, object]:
    started = time.monotonic()
    before = parse_cash(_body(reader.get(TournamentEndpoint.INFO, slug)), slug)
    positions = parse_tournament_positions(_body(reader.get(TournamentEndpoint.POSITIONS, slug)))
    orders = _history(reader, slug, before.tournament_id, "orders")
    fills = _history(reader, slug, before.tournament_id, "fills")
    # Full repeated reads detect activity and pagination/projection movement.
    repeated_orders = _history(reader, slug, before.tournament_id, "orders")
    repeated_fills = _history(reader, slug, before.tournament_id, "fills")
    repeated_positions = parse_tournament_positions(
        _body(reader.get(TournamentEndpoint.POSITIONS, slug))
    )
    after = parse_cash(_body(reader.get(TournamentEndpoint.INFO, slug)), slug)
    checks = {
        "cash_unchanged": before == after,
        "positions_unchanged": positions == repeated_positions,
        "orders_unchanged": orders == repeated_orders,
        "fills_unchanged": fills == repeated_fills,
        "active_member": before.active_member,
        "enrolled_member": before.enrolled,
        "tournament_active": before.status == "active",
        "cash_matches_seed": before.cash == before.initial_balance,
        "within_read_budget": time.monotonic() - started <= 30,
        "shared_history_checkpoint": orders.projection_sequence == fills.projection_sequence,
    }
    stable = all(checks.values())
    flat = (
        stable
        and not positions.positions
        and not orders.rows
        and not fills.rows
        and before.cash == before.initial_balance
        and positions.total_cost_basis == 0
        and positions.total_market_value == 0
        and positions.total_unrealized_pnl == 0
    )
    return {
        "event": "tournament_account_checked",
        "stable_bracketed_reads": stable,
        "flat_seed_account_verified": flat,
        "orders": len(orders.rows),
        "fills": len(fills.rows),
        "positions": len(positions.positions),
        "history_complete": True,
        "checks": checks,
        "account_reconciled": False,
        "reason": "atomic_account_checkpoint_and_economic_ledger_proof_required",
        "order_submission_available": False,
    }
