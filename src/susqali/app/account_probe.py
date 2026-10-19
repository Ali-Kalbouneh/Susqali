"""Bracketed tournament-scoped account diagnostic without persistence or trading."""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from typing import Literal, Protocol
from uuid import uuid4

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.account import (
    HistoryPage,
    ReadFill,
    ReadOrder,
    parse_cash,
    parse_history,
)
from susqali.adapters.susq.economic import EconomicEntry, parse_collateral, parse_economic
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.adapters.susq.readonly import (
    SusqContractError,
    TournamentPositions,
    parse_tournament_positions,
)
from susqali.execution.account_budget import AccountBudgetError, purchase_account_budget
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.purchase_ledger import PurchaseLedgerError, reconstruct_purchases
from susqali.execution.state_store import (
    AccountSnapshot,
    PositionRecord,
    SQLiteStateStore,
    reconcile_snapshots,
)
from susqali.risk.portfolio import ContractSide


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
            expected_tournament_id=tournament_id,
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


def _economic_history(
    reader: AccountReader, slug: str, tournament_id: str
) -> tuple[EconomicEntry, ...]:
    entries: list[EconomicEntry] = []
    cursors: set[str] = set()
    cursor = None
    for _ in range(50):
        page = parse_economic(
            _body(reader.get(TournamentEndpoint.TRANSACTIONS, slug, cursor=cursor)), tournament_id
        )
        entries.extend(page.entries)
        if len({entry.event_id for entry in entries}) != len(entries):
            raise SusqContractError("economic_duplicate_id")
        if page.cursor is None:
            return tuple(entries)
        if page.cursor in cursors:
            raise SusqContractError("economic_cursor_cycle")
        cursor = page.cursor
        cursors.add(cursor)
    raise SusqContractError("economic_page_limit_exceeded")


@dataclass(frozen=True, slots=True, repr=False)
class AccountReadRound:
    positions: TournamentPositions
    orders: HistoryPage
    fills: HistoryPage
    entries: tuple[EconomicEntry, ...]
    collateral: tuple[tuple[str, Decimal], ...]


def _read_round(
    reader: AccountReader, slug: str, tournament_id: str, *, economic: bool, parallel: bool
) -> AccountReadRound:
    def positions() -> TournamentPositions:
        return parse_tournament_positions(_body(reader.get(TournamentEndpoint.POSITIONS, slug)))

    def entries() -> tuple[EconomicEntry, ...]:
        return _economic_history(reader, slug, tournament_id) if economic else ()

    def collateral() -> tuple[tuple[str, Decimal], ...]:
        return (
            parse_collateral(
                _body(reader.get(TournamentEndpoint.COLLATERAL, slug, tournament_id=tournament_id)),
                tournament_id,
            )
            if economic
            else ()
        )

    if not parallel:
        return AccountReadRound(
            positions(),
            _history(reader, slug, tournament_id, "orders"),
            _history(reader, slug, tournament_id, "fills"),
            entries(),
            collateral(),
        )
    # Pagination remains sequential within a view; rounds and cash brackets remain ordered.
    # Transport calls share the locked rolling read budget. No background reads escape a round.
    with ThreadPoolExecutor(max_workers=5, thread_name_prefix="account-read") as pool:
        p = pool.submit(positions)
        o = pool.submit(_history, reader, slug, tournament_id, "orders")
        f = pool.submit(_history, reader, slug, tournament_id, "fills")
        e = pool.submit(entries)
        c = pool.submit(collateral)
        return AccountReadRound(p.result(), o.result(), f.result(), e.result(), c.result())


def _opening_balance_only(entries: tuple[EconomicEntry, ...], initial: Decimal) -> bool:
    if len(entries) != 1:
        return False
    entry = entries[0]
    return (
        entry.kind == "deposit"
        and entry.transaction_type == "OPENING_BALANCE"
        and entry.amount == initial
        and entry.quantity == 0
        and entry.price is None
        and entry.order_type is None
        and entry.outstanding_advance in (None, Decimal(0))
        and entry.exchange_id is None
        and entry.market_id is None
        and entry.component_id is None
        and entry.settlement_option is None
        and entry.cost_basis is None
        and entry.settlement_type is None
    )


def _display_amount_matches(reported: Decimal, exact: Decimal) -> bool:
    """Match exact values or the venue's two-decimal display representation."""
    with localcontext(Context(prec=80)):
        return reported == exact or reported == exact.quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )


def probe_account(
    reader: AccountReader,
    *,
    slug: str = "midterm-elections",
    economic: bool = False,
    parallel: bool = False,
    seed_store: SQLiteStateStore | None = None,
    purchase_store: SQLiteStateStore | None = None,
    intent_store: SQLiteIntentStore | None = None,
    allow_sales: bool = False,
) -> dict[str, object]:
    if type(allow_sales) is not bool or (allow_sales and purchase_store is None):
        raise SusqContractError("sale_reconciliation_scope_required")
    if (seed_store is not None or purchase_store is not None) and not economic:
        raise SusqContractError("seed_reconciliation_requires_economic_history")
    if seed_store is not None and purchase_store is not None:
        raise SusqContractError("account_proof_scope_conflict")
    if intent_store is not None and purchase_store is None:
        raise SusqContractError("linked_account_proof_requires_purchase_state")
    journal_before = intent_store.all() if intent_store is not None else ()
    started = time.monotonic()
    before = parse_cash(_body(reader.get(TournamentEndpoint.INFO, slug)), slug)
    first = _read_round(reader, slug, before.tournament_id, economic=economic, parallel=parallel)
    repeated = _read_round(reader, slug, before.tournament_id, economic=economic, parallel=parallel)
    positions, orders, fills = first.positions, first.orders, first.fills
    entries, collateral = first.entries, first.collateral
    repeated_positions, repeated_orders, repeated_fills = (
        repeated.positions,
        repeated.orders,
        repeated.fills,
    )
    economic_evidence: dict[str, object] = {}
    if economic:
        economic_evidence = {
            "economic_history_complete": True,
            "economic_entries": len(entries),
            "economic_history_unchanged": entries == repeated.entries,
            "opening_balance_only": _opening_balance_only(entries, before.initial_balance),
            "collateral_components": len(collateral),
            "collateral_unchanged": collateral == repeated.collateral,
            "zero_collateral_advance": all(amount == 0 for _, amount in collateral),
            "atomic_account_witness_available": False,
        }
    after = parse_cash(_body(reader.get(TournamentEndpoint.INFO, slug)), slug)
    checks = {
        "cash_unchanged": before == after,
        "positions_unchanged": positions == repeated_positions,
        "orders_unchanged": orders.rows == repeated_orders.rows,
        "fills_unchanged": fills.rows == repeated_fills.rows,
        "active_member": before.active_member,
        "enrolled_member": before.enrolled,
        "tournament_active": before.status == "active",
        "cash_matches_seed": before.cash == before.initial_balance,
        "within_read_budget": time.monotonic() - started <= 30,
        "history_checkpoints_nondecreasing": all(
            first.projection_sequence is not None
            and second.projection_sequence is not None
            and second.projection_sequence >= first.projection_sequence
            for first, second in ((orders, repeated_orders), (fills, repeated_fills))
        ),
    }
    # A traded account can be stable without still holding its opening cash.
    # Seed equality belongs only to the narrow initial-account proof.
    stable = all(value for name, value in checks.items() if name != "cash_matches_seed")
    if economic:
        stable = (
            stable
            and economic_evidence["economic_history_unchanged"] is True
            and (economic_evidence["collateral_unchanged"] is True)
        )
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
    if economic:
        flat = (
            flat
            and (not entries or economic_evidence["opening_balance_only"] is True)
            and economic_evidence["zero_collateral_advance"] is True
        )
    reconciliation: dict[str, object] = {
        "account_reconciled": False,
        "reason": "atomic_account_checkpoint_and_economic_ledger_proof_required",
    }
    if seed_store is not None:
        reconciliation.update(reconciliation_scope="flat_seed_only", seed_state_persisted=False)
        # A deliberately narrow initial-state proof: derive expected cash from
        # the one complete opening deposit, independently of reported balance.
        # Any trading/economic activity or collateral needs a full ledger adapter.
        if flat and economic_evidence["opening_balance_only"] is True and not collateral:
            observed_at = datetime.now(UTC)
            entry = entries[0]
            assert entry.amount is not None
            expected = AccountSnapshot(entry.at, entry.amount, (), ())
            observed = AccountSnapshot(observed_at, after.cash, (), ())
            prior = seed_store.latest()
            if (
                entry.at <= observed_at
                and reconcile_snapshots(expected, observed).matches
                and (prior is None or reconcile_snapshots(prior.snapshot, observed).matches)
            ):
                saved = seed_store.append("seed-read-" + uuid4().hex, observed)
                recovered = seed_store.latest()
                if recovered != saved:
                    raise SusqContractError("seed_state_recovery_conflict")
                reconciliation.update(
                    account_reconciled=True,
                    seed_state_persisted=True,
                    seed_state_revision=saved.revision,
                    reason="complete_flat_seed_history_matches_durable_state",
                )
            else:
                reconciliation["reason"] = "seed_state_mismatch"
        else:
            reconciliation["reason"] = "seed_proof_incomplete_or_nonflat"
    if purchase_store is not None:
        reconciliation.update(
            purchase_ledger_verified=False,
            purchase_ledger_persisted=False,
            reconciliation_scope="closed_one_side_purchases_only",
            reason="purchase_ledger_proof_incomplete",
        )
        if intent_store is not None:
            reconciliation.update(
                reconciliation_scope="linked_one_side_purchase_budget",
                linked_purchase_budget_verified=False,
                unresolved_orders=True,
            )
        if allow_sales:
            reconciliation["reconciliation_scope"] = (
                "linked_cash_trades" if intent_store is not None else "closed_cash_trades"
            )
        if stable and not collateral:
            try:
                observed_at = datetime.now(UTC)
                ledger = reconstruct_purchases(
                    entries,
                    tuple(row for row in orders.rows if isinstance(row, ReadOrder)),
                    tuple(row for row in fills.rows if isinstance(row, ReadFill)),
                    tournament_id=before.tournament_id,
                    observed_at=observed_at,
                    allow_open_orders=intent_store is not None,
                    allow_sales=allow_sales,
                )
                actual_positions = tuple(
                    PositionRecord(
                        p.exchange_id,
                        p.market_id,
                        ContractSide.YES if p.quantity > 0 else ContractSide.NO,
                        p.quantity.copy_abs(),
                        p.cost_basis,
                    )
                    for p in positions.positions
                    if p.quantity != 0
                )
                if any(
                    p.settled or (p.quantity == 0 and (p.cost_basis != 0 or p.lots))
                    for p in positions.positions
                ):
                    raise PurchaseLedgerError("purchase_ledger_position_state_unsupported")
                expected_positions = {
                    (p.exchange_id, p.market_id, p.side): p for p in ledger.positions
                }
                normalized_positions = []
                for position in actual_positions:
                    expected_position = expected_positions.get(
                        (position.exchange_id, position.market_id, position.side)
                    )
                    if (
                        expected_position is None
                        or position.quantity != expected_position.quantity
                        or not _display_amount_matches(
                            position.cost_basis, expected_position.cost_basis
                        )
                    ):
                        raise PurchaseLedgerError("purchase_ledger_account_mismatch")
                    normalized_positions.append(expected_position)
                with localcontext(Context(prec=80)):
                    reported_total = sum((p.cost_basis for p in actual_positions), Decimal(0))
                if not (
                    _display_amount_matches(positions.total_cost_basis, ledger.total_cost_basis)
                    or positions.total_cost_basis == reported_total
                ):
                    raise PurchaseLedgerError("purchase_ledger_position_summary_mismatch")
                if not _display_amount_matches(after.cash, ledger.balance):
                    raise PurchaseLedgerError("purchase_ledger_account_mismatch")
                actual_positions = tuple(normalized_positions)
                observed = AccountSnapshot(observed_at, ledger.balance, actual_positions, ())
                if not reconcile_snapshots(ledger.snapshot(observed_at), observed).matches:
                    raise PurchaseLedgerError("purchase_ledger_account_mismatch")
                prior = purchase_store.latest()
                if intent_store is not None:
                    if journal_before != intent_store.all():
                        raise AccountBudgetError("account_budget_journal_changed_during_reads")
                    opening = tuple(e for e in entries if e.kind == "deposit")
                    if len(opening) != 1 or opening[0].amount != before.initial_balance:
                        raise AccountBudgetError("account_budget_opening_balance_mismatch")
                    assert (
                        orders.projection_sequence is not None
                        and fills.projection_sequence is not None
                    )
                    budget = purchase_account_budget(
                        entries,
                        tuple(row for row in orders.rows if isinstance(row, ReadOrder)),
                        tuple(row for row in fills.rows if isinstance(row, ReadFill)),
                        journal_before,
                        tournament_id=before.tournament_id,
                        observed_at=observed_at,
                        reported_balance=ledger.balance,
                        reported_positions=actual_positions,
                        projection_sequence=min(
                            orders.projection_sequence, fills.projection_sequence
                        ),
                        previous_snapshot=prior.snapshot if prior is not None else None,
                        allow_sales=allow_sales,
                    )
                    observed = budget.snapshot
                elif prior is not None and prior.snapshot.orders:
                    raise PurchaseLedgerError("purchase_ledger_local_order_state_unverified")
                saved = purchase_store.append_with_economic_history(
                    "purchase-read-" + uuid4().hex,
                    observed,
                    entries,
                    tournament_id=before.tournament_id,
                    proof_scope=(
                        "linked_cash_trades" if intent_store is not None else "closed_cash_trades"
                    )
                    if allow_sales
                    else (
                        "linked_one_side_purchase_budget"
                        if intent_store is not None
                        else "closed_one_side_purchases_only"
                    ),
                )
                if purchase_store.latest() != saved:
                    raise SusqContractError("purchase_state_recovery_conflict")
                if intent_store is not None:
                    if journal_before != intent_store.all():
                        raise AccountBudgetError("account_budget_journal_changed_before_completion")
                    reconciliation.update(
                        linked_purchase_budget_verified=True,
                        unresolved_orders=budget.unresolved_orders,
                    )
                reconciliation.update(
                    purchase_ledger_verified=True,
                    purchase_ledger_persisted=True,
                    purchase_state_revision=saved.revision,
                    reason="purchase_ledger_verified_full_lifecycle_proof_required",
                )
                reconciliation.update(
                    initial_balance=str(ledger.initial_balance),
                    peak_equity_bound=str(ledger.peak_equity_bound),
                    realized_pnl=str(ledger.realized_pnl),
                    cash_trades_verified=allow_sales,
                )
            except (PurchaseLedgerError, AccountBudgetError) as exc:
                reconciliation["reason"] = str(exc)
        # Purchase arithmetic alone never asserts complete order/account recovery.
        reconciliation["account_reconciled"] = False
    return {
        "event": "tournament_account_checked",
        "stable_bracketed_reads": stable,
        "flat_seed_account_verified": flat,
        "orders": len(orders.rows),
        "fills": len(fills.rows),
        "positions": len(positions.positions),
        "history_complete": True,
        "parallel_read_rounds": parallel,
        "checks": checks,
        "projection_observation": {
            "orders_checkpoint_unchanged": orders.projection_sequence
            == repeated_orders.projection_sequence,
            "fills_checkpoint_unchanged": fills.projection_sequence
            == repeated_fills.projection_sequence,
            "shared_first_round_checkpoint": orders.projection_sequence
            == fills.projection_sequence,
            "shared_second_round_checkpoint": repeated_orders.projection_sequence
            == repeated_fills.projection_sequence,
        },
        **economic_evidence,
        **reconciliation,
        "order_submission_available": False,
    }
