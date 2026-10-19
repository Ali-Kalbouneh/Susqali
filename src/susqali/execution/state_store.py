"""Crash-safe local snapshots for account and order reconciliation.

The store contains only normalized competition state; callers must not persist raw
venue responses, credentials, or profile data here.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from susqali.adapters.susq.economic import EconomicEntry
from susqali.domain.values import (
    Identifier,
    Quantity,
    decoded_fill_quantity,
    encoded_fill_quantity,
    utc,
)
from susqali.execution.economic_history import (
    EconomicHistoryError,
    history_payload,
    history_rows,
    require_extension,
)
from susqali.execution.orders import OrderFill, OrderState, OrderStatus
from susqali.risk.portfolio import ContractSide


class StateStoreError(RuntimeError):
    """Durable state is unavailable, invalid, or conflicts with prior evidence."""


@dataclass(frozen=True, slots=True)
class PositionRecord:
    exchange_id: Identifier
    market_id: Identifier
    side: ContractSide
    quantity: Decimal
    cost_basis: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.exchange_id, Identifier) or not isinstance(
            self.market_id, Identifier
        ):
            raise StateStoreError("Position identifiers must be validated")
        if not isinstance(self.side, ContractSide):
            raise StateStoreError("Position side must be explicit")
        if any(
            not isinstance(value, Decimal) or not value.is_finite() or value < 0
            for value in (self.quantity, self.cost_basis)
        ):
            raise StateStoreError("Position quantity and cost basis must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    captured_at: datetime
    balance: Decimal
    positions: tuple[PositionRecord, ...]
    orders: tuple[OrderState, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.captured_at, datetime):
            raise StateStoreError("Snapshot timestamp must be a datetime")
        object.__setattr__(self, "captured_at", utc(self.captured_at))
        if (
            not isinstance(self.balance, Decimal)
            or not self.balance.is_finite()
            or self.balance < 0
        ):
            raise StateStoreError("Balance must be a finite nonnegative Decimal")
        if type(self.positions) is not tuple or any(
            not isinstance(item, PositionRecord) for item in self.positions
        ):
            raise StateStoreError("Positions must be an immutable typed tuple")
        if type(self.orders) is not tuple or any(
            not isinstance(item, OrderState) for item in self.orders
        ):
            raise StateStoreError("Orders must be an immutable typed tuple")
        object.__setattr__(
            self,
            "orders",
            tuple(
                sorted(
                    (
                        replace(
                            order,
                            fills=tuple(sorted(order.fills, key=lambda fill: fill.fill_id.value)),
                        )
                        for order in self.orders
                    ),
                    key=lambda order: order.order_id.value,
                )
            ),
        )
        object.__setattr__(
            self,
            "positions",
            tuple(
                sorted(
                    self.positions,
                    key=lambda item: (
                        item.exchange_id.value,
                        item.market_id.value,
                        item.side.value,
                    ),
                )
            ),
        )
        position_keys = [
            (item.exchange_id.value, item.market_id.value, item.side.value)
            for item in self.positions
        ]
        if len(position_keys) != len(set(position_keys)):
            raise StateStoreError("Account snapshot contains duplicate positions")
        if len({item.order_id for item in self.orders}) != len(self.orders):
            raise StateStoreError("Account snapshot contains duplicate orders")


@dataclass(frozen=True, slots=True)
class StoredSnapshot:
    revision: int
    source_id: str
    snapshot: AccountSnapshot


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    matches: bool
    balance_matches: bool
    positions_match: bool
    orders_match: bool


def reconcile_snapshots(
    expected: AccountSnapshot, observed: AccountSnapshot
) -> ReconciliationResult:
    """Require exact balance, position, order, and stable-fill agreement."""
    if not isinstance(expected, AccountSnapshot) or not isinstance(observed, AccountSnapshot):
        raise StateStoreError("Reconciliation requires validated account snapshots")
    if observed.captured_at < expected.captured_at:
        raise StateStoreError("Stale observation cannot reconcile newer account evidence")
    balance_matches = expected.balance == observed.balance
    positions_match = expected.positions == observed.positions
    orders_match = expected.orders == observed.orders
    return ReconciliationResult(
        balance_matches and positions_match and orders_match,
        balance_matches,
        positions_match,
        orders_match,
    )


def _payload(snapshot: AccountSnapshot) -> bytes:
    orders = []
    for order in sorted(snapshot.orders, key=lambda item: item.order_id.value):
        orders.append(
            {
                "order_id": order.order_id.value,
                "requested": order.requested_quantity.units,
                **({"accepted": order.accepted_quantity.units} if order.accepted_quantity else {}),
                "status": order.status.value,
                "filled": encoded_fill_quantity(order.filled_quantity),
                "venue_order_id": order.venue_order_id.value if order.venue_order_id else None,
                "uncertain_from": order.uncertain_from.value if order.uncertain_from else None,
                "fills": [
                    {"id": fill.fill_id.value, "quantity": encoded_fill_quantity(fill.quantity)}
                    for fill in sorted(order.fills, key=lambda item: item.fill_id.value)
                ],
            }
        )
    value = {
        "captured_at": snapshot.captured_at.isoformat(),
        "balance": str(snapshot.balance),
        "positions": [
            {
                "exchange_id": item.exchange_id.value,
                "market_id": item.market_id.value,
                "side": item.side.value,
                "quantity": str(item.quantity),
                "cost_basis": str(item.cost_basis),
            }
            for item in sorted(
                snapshot.positions,
                key=lambda item: (item.exchange_id.value, item.market_id.value, item.side.value),
            )
        ],
        "orders": orders,
    }
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _decimal_string(value: object) -> Decimal:
    if not isinstance(value, str):
        raise StateStoreError("Stored amounts must use decimal strings")
    return Decimal(value)


def _reject_float(value: str) -> None:
    raise StateStoreError("Stored amounts must use decimal strings, not JSON floats")


def _decode(payload: bytes) -> AccountSnapshot:
    try:
        value = json.loads(payload, parse_float=_reject_float)
        positions = tuple(
            PositionRecord(
                Identifier(item["exchange_id"]),
                Identifier(item["market_id"]),
                ContractSide(item["side"]),
                _decimal_string(item["quantity"]),
                _decimal_string(item["cost_basis"]),
            )
            for item in value["positions"]
        )
        orders = tuple(
            OrderState(
                order_id=Identifier(item["order_id"]),
                requested_quantity=Quantity(item["requested"]),
                status=OrderStatus(item["status"]),
                filled_quantity=decoded_fill_quantity(item["filled"]),
                venue_order_id=(
                    Identifier(item["venue_order_id"]) if item["venue_order_id"] else None
                ),
                fills=tuple(
                    OrderFill(Identifier(fill["id"]), decoded_fill_quantity(fill["quantity"]))
                    for fill in item["fills"]
                ),
                uncertain_from=(
                    OrderStatus(item["uncertain_from"]) if item["uncertain_from"] else None
                ),
                accepted_quantity=(
                    Quantity(item["accepted"]) if item.get("accepted") is not None else None
                ),
            )
            for item in value["orders"]
        )
        return AccountSnapshot(
            datetime.fromisoformat(value["captured_at"]),
            _decimal_string(value["balance"]),
            positions,
            orders,
        )
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise StateStoreError("Stored snapshot is malformed") from exc


class SQLiteStateStore:
    """Append-only, checksummed account snapshots with idempotent source IDs."""

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        if self._path in (":memory:", ""):
            raise StateStoreError("Durable snapshots require a filesystem database path")
        try:
            path = Path(self._path)
            if path.is_symlink():
                raise StateStoreError("Durable snapshot path cannot be a symlink")
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not path.exists():
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(descriptor)
            path.chmod(0o600)
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS account_snapshots (
                        revision INTEGER PRIMARY KEY AUTOINCREMENT,
                        source_id TEXT NOT NULL UNIQUE,
                        payload BLOB NOT NULL,
                        sha256 TEXT NOT NULL
                    )"""
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS account_economic_witnesses "
                    "(revision INTEGER PRIMARY KEY REFERENCES account_snapshots(revision), "
                    "payload BLOB NOT NULL, sha256 TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS account_economic_boundary "
                    "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                    "first_revision INTEGER NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS account_proof_scopes "
                    "(revision INTEGER PRIMARY KEY REFERENCES account_snapshots(revision), "
                    "scope TEXT NOT NULL)"
                )
        except (sqlite3.Error, OSError) as exc:
            raise StateStoreError("Unable to initialize durable state store") from exc

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def append(self, source_id: str, snapshot: AccountSnapshot) -> StoredSnapshot:
        return self._append(source_id, snapshot, economic_payload=None)

    def append_with_economic_history(
        self,
        source_id: str,
        snapshot: AccountSnapshot,
        entries: tuple[EconomicEntry, ...],
        *,
        tournament_id: str,
        proof_scope: str = "economic_history_only",
    ) -> StoredSnapshot:
        """Commit normalized account and immutable financial history together."""
        try:
            if proof_scope not in (
                "economic_history_only",
                "closed_one_side_purchases_only",
                "linked_one_side_purchase_budget",
                "linked_cash_trades",
                "closed_cash_trades",
            ):
                raise StateStoreError("Account proof scope invalid")
            payload = history_payload(entries, tournament_id)
            return self._append(
                source_id, snapshot, economic_payload=payload, proof_scope=proof_scope
            )
        except (EconomicHistoryError, ValueError, TypeError, KeyError):
            raise StateStoreError("Economic history verification failed") from None

    def _append(
        self,
        source_id: str,
        snapshot: AccountSnapshot,
        *,
        economic_payload: bytes | None,
        proof_scope: str | None = None,
    ) -> StoredSnapshot:
        if not isinstance(source_id, str) or not source_id or len(source_id) > 128:
            raise StateStoreError("Snapshot source identity must be nonempty and bounded")
        if not isinstance(snapshot, AccountSnapshot):
            raise StateStoreError("Only validated account snapshots may be stored")
        payload = _payload(snapshot)
        digest = hashlib.sha256(payload).hexdigest()
        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                prior_economic = self._economic_history(connection)
                prior = connection.execute(
                    "SELECT revision, payload, sha256 FROM account_snapshots WHERE source_id=?",
                    (source_id,),
                ).fetchone()
                if prior is not None:
                    if prior[1] != payload or prior[2] != digest:
                        raise StateStoreError(
                            "Snapshot source identity conflicts with prior evidence"
                        )
                    witness = connection.execute(
                        "SELECT payload FROM account_economic_witnesses WHERE revision=?",
                        (prior[0],),
                    ).fetchone()
                    if (bytes(witness[0]) if witness else None) != economic_payload:
                        raise StateStoreError(
                            "Economic source identity conflicts with prior evidence"
                        )
                    scope = connection.execute(
                        "SELECT scope FROM account_proof_scopes WHERE revision=?", (prior[0],)
                    ).fetchone()
                    if (scope[0] if scope else None) != proof_scope:
                        raise StateStoreError("Account proof source scope conflicts")
                    connection.execute("COMMIT")
                    return StoredSnapshot(int(prior[0]), source_id, snapshot)
                if prior_economic is not None:
                    if economic_payload is None:
                        raise StateStoreError("Economic history cannot be omitted")
                    require_extension(prior_economic, economic_payload)
                latest = connection.execute(
                    "SELECT revision, payload, sha256 FROM account_snapshots "
                    "ORDER BY revision DESC LIMIT 1"
                ).fetchone()
                if latest is not None:
                    latest_payload = bytes(latest[1])
                    if hashlib.sha256(latest_payload).hexdigest() != latest[2]:
                        raise StateStoreError("Stored snapshot checksum mismatch; refusing append")
                    previous = _decode(latest_payload)
                    if snapshot.captured_at == previous.captured_at and payload != latest_payload:
                        raise StateStoreError("Conflicting snapshots have the same timestamp")
                    if snapshot.captured_at < previous.captured_at:
                        raise StateStoreError(
                            "Stale snapshot cannot replace newer account evidence"
                        )
                cursor = connection.execute(
                    "INSERT INTO account_snapshots(source_id,payload,sha256) VALUES(?,?,?)",
                    (source_id, payload, digest),
                )
                if cursor.lastrowid is None:
                    raise StateStoreError("Durable snapshot did not receive a revision")
                revision = int(cursor.lastrowid)
                if economic_payload is not None:
                    connection.execute(
                        "INSERT INTO account_proof_scopes VALUES (?,?)", (revision, proof_scope)
                    )
                    connection.execute(
                        "INSERT OR IGNORE INTO account_economic_boundary VALUES (1,?)", (revision,)
                    )
                    connection.execute(
                        "INSERT INTO account_economic_witnesses VALUES (?,?,?)",
                        (revision, economic_payload, hashlib.sha256(economic_payload).hexdigest()),
                    )
                connection.execute("COMMIT")
                return StoredSnapshot(revision, source_id, snapshot)
        except (sqlite3.Error, OSError) as exc:
            raise StateStoreError("Unable to append durable account snapshot") from exc

    def latest(self) -> StoredSnapshot | None:
        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN")
                self._economic_history(connection)
                row = connection.execute(
                    "SELECT revision, source_id, payload, sha256 "
                    "FROM account_snapshots ORDER BY revision DESC LIMIT 1"
                ).fetchone()
                connection.execute("COMMIT")
        except (sqlite3.Error, OSError) as exc:
            raise StateStoreError("Unable to load durable account snapshot") from exc
        if row is None:
            return None
        payload = bytes(row[2])
        if hashlib.sha256(payload).hexdigest() != row[3]:
            raise StateStoreError("Stored snapshot checksum mismatch; refusing recovery")
        return StoredSnapshot(int(row[0]), str(row[1]), _decode(payload))

    @staticmethod
    def _economic_history(connection: sqlite3.Connection) -> bytes | None:
        previous: bytes | None = None
        economic_revision = 0
        try:
            boundary = connection.execute(
                "SELECT first_revision FROM account_economic_boundary WHERE singleton=1"
            ).fetchone()
            for count, (revision, raw, sha) in enumerate(
                connection.execute(
                    "SELECT revision,payload,sha256 FROM account_economic_witnesses "
                    "ORDER BY revision LIMIT 10001"
                ),
                start=1,
            ):
                raw = bytes(raw)
                if (
                    count > 10000
                    or boundary is None
                    or (count == 1 and revision != boundary[0])
                    or (previous is not None and revision != economic_revision + 1)
                    or hashlib.sha256(raw).hexdigest() != sha
                ):
                    raise StateStoreError("Economic history integrity failure")
                history_rows(raw)
                if previous is not None:
                    require_extension(previous, raw)
                previous, economic_revision = raw, revision
            if boundary is not None and previous is None:
                raise StateStoreError("Economic history is missing")
            if (
                previous is not None
                and economic_revision
                != connection.execute("SELECT MAX(revision) FROM account_snapshots").fetchone()[0]
            ):
                raise StateStoreError("Economic history revision mismatch")
            return previous
        except (EconomicHistoryError, ValueError, TypeError, KeyError):
            raise StateStoreError("Economic history verification failed") from None
