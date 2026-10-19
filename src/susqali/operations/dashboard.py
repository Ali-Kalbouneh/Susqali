"""Private monitoring snapshots. Never initialize a writer or contact a venue."""

from __future__ import annotations

import hashlib
import html
import json
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime
from decimal import Context, Decimal, localcontext
from pathlib import Path
from typing import Any

from susqali.execution.cash_admission import cash_hold
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.state_store import AccountSnapshot, _decode
from susqali.finance.recording import decode_evaluation

UNITS = (
    "susqali-first-live-stage.service",
    "susqali-trading.service",
    "susqali-capture.service",
)


def _connect(path: Path) -> sqlite3.Connection:
    if path.is_symlink() or not path.is_file():
        raise ValueError("monitor_database_missing")
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    connection.execute("PRAGMA query_only=ON")
    connection.execute("BEGIN")
    return connection


def _account(root: Path) -> dict[str, Any]:
    with closing(_connect(root / "account.sqlite3")) as connection:
        row = connection.execute(
            "SELECT revision,payload,sha256 FROM account_snapshots ORDER BY revision DESC LIMIT 1"
        ).fetchone()
        if row is None:
            raise ValueError("monitor_account_empty")
        if hashlib.sha256(bytes(row[1])).hexdigest() != row[2]:
            raise ValueError("monitor_account_checksum")
        snapshot = _decode(bytes(row[1]))
        # Reuse the existing verified intent fold without calling its write-capable constructor.
        reader = object.__new__(SQLiteIntentStore)
        intents = tuple(reader._replay(connection)[0].values())
        scope = connection.execute(
            "SELECT scope FROM account_proof_scopes WHERE revision=?", (row[0],)
        ).fetchone()
        expected = AccountSnapshot(
            snapshot.captured_at,
            snapshot.balance,
            snapshot.positions,
            tuple(item.state for item in intents),
        )
        matches = expected == snapshot
        with localcontext(Context(prec=80)):
            try:
                reserved: Decimal | None = sum((cash_hold(item) for item in intents), Decimal(0))
            except ValueError:
                reserved = None
            available = (
                snapshot.balance - reserved
                if matches
                and reserved is not None
                and scope
                and scope[0] in ("linked_one_side_purchase_budget", "linked_cash_trades")
                else None
            )
        commands = {item.state.order_id.value: item.command for item in intents}
        # The journal can lead the account snapshot after submission. Prefer its
        # state by local identity, including newly acknowledged venue identities.
        states = {state.order_id.value: state for state in snapshot.orders}
        states.update({item.state.order_id.value: item.state for item in intents})
        orders = []
        for state in states.values():
            command = commands.get(state.order_id.value)
            orders.append(
                {
                    "id": state.venue_order_id.value
                    if state.venue_order_id
                    else state.order_id.value,
                    "exchange": command.exchange_id.value if command else "unknown",
                    "side": command.side.value if command else "unknown",
                    "action": command.action.value if command else "unknown",
                    "price": str(command.limit_price.decimal())
                    if command and command.limit_price
                    else "unknown",
                    "quantity": str(state.executable_quantity.units),
                    "filled": str(state.filled_quantity.units),
                    "status": state.status.value,
                }
            )
        terminal = {"filled", "cancelled", "expired", "rejected"}
        orders.sort(key=lambda order: order["status"] in terminal)
        return {
            "as_of": snapshot.captured_at.isoformat(),
            "revision": row[0],
            "cash": str(snapshot.balance),
            "reserved": str(reserved) if reserved is not None else None,
            "available": str(available) if available is not None else None,
            "journal_matches_snapshot": matches,
            "proof_scope": scope[0] if scope else "unverified",
            "orders": orders[:40],
            "order_count": len(orders),
            "open_count": sum(order["status"] not in terminal for order in orders),
            "positions": [
                {
                    "market": item.market_id.value,
                    "exchange": item.exchange_id.value,
                    "side": item.side.value,
                    "quantity": str(item.quantity),
                    "cost_basis": str(item.cost_basis),
                }
                for item in snapshot.positions[:40]
            ],
            "position_count": len(snapshot.positions),
            "intent_count": len(intents),
        }


def _decisions(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    decisions: list[dict[str, Any]] = []
    feeds: dict[tuple[str, str], dict[str, Any]] = {}
    paths = sorted(root.glob("decisions-*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)[
        :3
    ]
    for path in paths:
        with closing(_connect(path)) as connection:
            rows = connection.execute(
                "SELECT payload,prior,digest FROM decision_events ORDER BY revision DESC LIMIT 8"
            ).fetchall()
        for payload, prior, digest in rows:
            payload = bytes(payload)
            if hashlib.sha256(prior.encode() + payload).hexdigest() != digest:
                raise ValueError("monitor_decision_checksum")
            code = json.loads(payload)["code_revision"]
            record = decode_evaluation(payload, code_revision=code)
            inputs, decision = record.inputs, record.decision
            market = inputs.market
            label = (
                f"{market.jurisdiction}-{market.district or market.office.value} "
                f"{market.party.value}"
            )
            decisions.append(
                {
                    "at": inputs.evaluated_at.isoformat(),
                    "market": label,
                    "action": decision.intent.action.value
                    if decision.intent
                    else decision.disposition.value,
                    "reason": decision.reason.value,
                    "fair_value": str(decision.reference.fair_probability)
                    if decision.reference and decision.reference.fair_probability is not None
                    else None,
                    "uncertainty": str(decision.uncertainty.value)
                    if decision.uncertainty
                    else None,
                    "account_reconciled_at_decision": inputs.account_reconciled,
                    "release": code[:7],
                }
            )
            for stream in inputs.state.streams:
                quote = stream.quote
                if quote is None or stream.market != market:
                    continue
                key = (quote.venue.value, label)
                previous = feeds.get(key)
                if previous and previous["observed_at"] >= inputs.evaluated_at.isoformat():
                    continue
                feeds[key] = {
                    "venue": quote.venue.value,
                    "market": label,
                    "observed_at": inputs.evaluated_at.isoformat(),
                    "event_at": quote.event_timestamp.isoformat(),
                    "received_at": quote.received_timestamp.isoformat(),
                    "status": quote.status.value,
                    "synchronized": stream.synchronized,
                    "bid": str(quote.best_bid.decimal()) if quote.best_bid else None,
                    "ask": str(quote.best_ask.decimal()) if quote.best_ask else None,
                    "bid_depth": str(quote.bid_size),
                    "ask_depth": str(quote.ask_size),
                }
    decisions.sort(key=lambda item: item["at"], reverse=True)
    return decisions[:12], list(feeds.values())[:18]


def worker_snapshot(base: Path = Path("/var/lib/susqali")) -> dict[str, Any]:
    """Collect fixed services and bounded private journal projections, independently."""
    services = {}
    for unit in UNITS:
        try:
            result = subprocess.run(
                ["systemctl", "is-active", unit],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            state = result.stdout.strip()
            services[unit] = (
                state
                if state in {"active", "inactive", "failed", "activating", "deactivating"}
                else "unknown"
            )
        except (OSError, subprocess.TimeoutExpired):
            services[unit] = "unknown"
    first, trading, _ = UNITS
    active = first if services[first] == "active" else trading
    root = base / ("live-ececbfe" if active == first else "trading")
    if services[first] != "active" and services[trading] != "active":
        candidates = [
            p
            for p in (base / "live-ececbfe", base / "trading")
            if (p / "account.sqlite3").is_file()
        ]
        if candidates:
            root = max(candidates, key=lambda p: (p / "account.sqlite3").stat().st_mtime)
    snapshot: dict[str, Any] = {
        "schema_version": 1,
        "captured_at": datetime.now(UTC).isoformat(),
        "services": services,
        "runtime": root.name,
        "mode": "one-share live canary"
        if services[first] == "active"
        else "controller active; authority not inferred"
        if services[trading] == "active"
        else "trading stopped",
        "halt": (root / "HALT").exists(),
        "halt_files": {
            name: (base / name / "HALT").is_file() for name in ("live-ececbfe", "trading")
        },
        "errors": [],
        "account": None,
        "decisions": [],
        "feeds": [],
    }
    try:
        snapshot["account"] = _account(root)
    except (OSError, sqlite3.Error, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError):
        snapshot["errors"].append("Account journal unavailable or invalid")
    try:
        snapshot["decisions"], snapshot["feeds"] = _decisions(root)
    except (OSError, sqlite3.Error, ValueError, RuntimeError, KeyError, TypeError, ArithmeticError):
        snapshot["errors"].append("Decision journal unavailable or invalid")
    # SSM inline output is bounded. Preserve counts and active orders, and make
    # any display truncation explicit instead of emitting invalid partial JSON.
    while len(json.dumps(snapshot).encode()) > 18_000:
        snapshot["display_truncated"] = True
        if snapshot["feeds"]:
            snapshot["feeds"].pop()
        elif snapshot["decisions"]:
            snapshot["decisions"].pop()
        elif snapshot["account"] and snapshot["account"]["positions"]:
            snapshot["account"]["positions"].pop()
        elif snapshot["account"] and len(snapshot["account"]["orders"]) > 1:
            snapshot["account"]["orders"].pop()
        else:
            break
    return snapshot


def render_dashboard(snapshot: dict[str, Any]) -> str:
    """Self-contained view with optional local emergency stop; no remote assets."""
    data = json.dumps(snapshot, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c")
    page = Path(__file__).with_name("dashboard.html").read_text()
    return page.replace("__DATA__", data).replace(
        "__TIME__", html.escape(str(snapshot.get("captured_at", "Unavailable")))
    )
