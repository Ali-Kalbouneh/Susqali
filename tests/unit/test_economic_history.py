import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from decimal import Context, Decimal, localcontext
from pathlib import Path

import pytest

from susqali.adapters.susq.economic import EconomicEntry
from susqali.execution.economic_history import (
    EconomicHistoryError,
    history_payload,
    history_rows,
    require_extension,
)
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore, StateStoreError
from tests.unit.test_purchase_ledger import OBSERVED, TID, seed, trade


def snapshot(*, later: int = 0) -> AccountSnapshot:
    return AccountSnapshot(OBSERVED + timedelta(seconds=later), Decimal("98.74"), (), ())


def test_financial_rows_are_canonical_without_display_fields_or_decimal_context() -> None:
    expected = history_payload((seed(), trade()), TID)
    with localcontext(Context(prec=2)):
        actual = history_payload((replace(trade(), price=Decimal("0.4200")), seed()), TID)
    assert actual == expected and b'"price":"0.42"' in actual
    scope, rows = history_rows(actual)
    assert scope == TID and set(rows) == {"opening", "trade-1"}
    require_extension(actual, expected)


@pytest.mark.parametrize("fault", ["removed", "price", "quantity", "time", "scope"])
def test_financial_history_cannot_be_rewritten(fault: str) -> None:
    before = history_payload((seed(), trade()), TID)
    rows: tuple[EconomicEntry, ...] = (seed(), trade())
    scope = TID
    if fault == "removed":
        rows = (seed(),)
    elif fault == "price":
        rows = (seed(), replace(trade(), price=Decimal(".41")))
    elif fault == "quantity":
        rows = (seed(), replace(trade(), quantity=Decimal(2)))
    elif fault == "time":
        rows = (seed(), replace(trade(), at=OBSERVED))
    else:
        scope = "550e8400-e29b-41d4-a716-446655440000"
    with pytest.raises(EconomicHistoryError, match="revised_or_missing"):
        require_extension(before, history_payload(rows, scope))


def test_account_and_financial_rows_commit_together_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "private" / "account.sqlite3"
    store = SQLiteStateStore(path)
    first = store.append_with_economic_history(
        "first", snapshot(), (seed(), trade()), tournament_id=TID
    )
    assert SQLiteStateStore(path).latest() == first
    second = store.append_with_economic_history(
        "second",
        snapshot(later=1),
        (seed(), trade(), replace(trade(), event_id="trade-2", at=OBSERVED)),
        tournament_id=TID,
    )
    assert (
        store.append_with_economic_history(
            "first", snapshot(), (seed(), trade()), tournament_id=TID
        )
        == first
    )
    assert store.latest() == second and path.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(path)) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM account_economic_witnesses").fetchone()[0] == 2
        )


def test_changed_history_rolls_back_account_snapshot(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "account.sqlite3")
    first = store.append_with_economic_history(
        "first", snapshot(), (seed(), trade()), tournament_id=TID
    )
    with pytest.raises(StateStoreError, match="Economic history"):
        store.append_with_economic_history(
            "rewrite",
            snapshot(later=1),
            (seed(), replace(trade(), price=Decimal(".40"))),
            tournament_id=TID,
        )
    assert store.latest() == first
    with pytest.raises(StateStoreError, match="omitted"):
        store.append("without-history", snapshot(later=2))
    assert store.latest() == first


def test_failed_financial_insert_rolls_back_account_and_boundary(tmp_path: Path) -> None:
    path = tmp_path / "account.sqlite3"
    store = SQLiteStateStore(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TRIGGER fail_financial BEFORE INSERT ON account_economic_witnesses "
            "BEGIN SELECT RAISE(ABORT,'synthetic'); END"
        )
    with pytest.raises(StateStoreError):
        store.append_with_economic_history(
            "first", snapshot(), (seed(), trade()), tournament_id=TID
        )
    assert store.latest() is None
    with closing(sqlite3.connect(path)) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM account_economic_boundary").fetchone()[0] == 0
        )


@pytest.mark.parametrize(
    "fault",
    ["checksum", "removed_latest", "removed_first", "removed_all", "rewritten", "malformed"],
)
def test_corrupt_persisted_financial_history_blocks_startup(tmp_path: Path, fault: str) -> None:
    path = tmp_path / "account.sqlite3"
    store = SQLiteStateStore(path)
    store.append_with_economic_history("first", snapshot(), (seed(),), tournament_id=TID)
    store.append_with_economic_history(
        "second", snapshot(later=1), (seed(), trade()), tournament_id=TID
    )
    with closing(sqlite3.connect(path)) as connection:
        if fault == "checksum":
            connection.execute(
                "UPDATE account_economic_witnesses SET sha256='broken' WHERE revision=1"
            )
        elif fault.startswith("removed"):
            if fault == "removed_latest":
                connection.execute("DELETE FROM account_economic_witnesses WHERE revision=2")
            elif fault == "removed_first":
                connection.execute("DELETE FROM account_economic_witnesses WHERE revision=1")
            else:
                connection.execute("DELETE FROM account_economic_witnesses")
        else:
            payload = history_payload((replace(seed(), amount=Decimal(101)), trade()), TID)
            if fault == "malformed":
                payload = b'{"entries":[],"tournament_id":"invalid"}'
            connection.execute(
                "UPDATE account_economic_witnesses SET payload=?,sha256=? WHERE revision=2",
                (payload, hashlib.sha256(payload).hexdigest()),
            )
        connection.commit()
    with pytest.raises(StateStoreError):
        store.latest()
    with pytest.raises(StateStoreError):
        store.append_with_economic_history(
            "third", snapshot(later=2), (seed(), trade()), tournament_id=TID
        )


@pytest.mark.parametrize(
    "fault", ["duplicate", "empty", "nan", "large", "label", "integer", "fields"]
)
def test_invalid_financial_evidence_is_rejected(fault: str) -> None:
    entries: tuple[EconomicEntry, ...] = (seed(), trade())
    if fault == "duplicate":
        entries = (seed(), seed())
    elif fault == "empty":
        entries = ()
    elif fault == "nan":
        entries = (replace(seed(), amount=Decimal("NaN")),)
    elif fault == "large":
        entries = (replace(seed(), amount=Decimal("1E+1000000")),)
    elif fault == "label":
        entries = (replace(seed(), event_id="x" * 2049),)
    elif fault == "integer":
        entries = (replace(seed(), quantity=1),)  # type: ignore[arg-type]
    else:
        value = json.loads(history_payload(entries, TID))
        value["entries"][0]["extra"] = "forbidden"
        with pytest.raises(EconomicHistoryError):
            history_rows(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
        return
    with pytest.raises(EconomicHistoryError):
        history_payload(entries, TID)


@pytest.mark.parametrize(
    "fault",
    [
        "kind",
        "identity",
        "time_type",
        "naive_time",
        "number_type",
        "number_missing",
        "number_syntax",
        "number_nonfinite",
        "number_large",
        "field_type",
        "field_length",
        "order",
    ],
)
def test_valid_checksum_does_not_hide_malformed_financial_rows(fault: str) -> None:
    value = json.loads(history_payload((seed(), trade()), TID))
    row = value["entries"][0]
    if fault == "kind":
        row["kind"] = ""
    elif fault == "identity":
        row["event_id"] = None
    elif fault == "time_type":
        row["at"] = None
    elif fault == "naive_time":
        row["at"] = "2026-10-01T12:00:00"
    elif fault == "number_type":
        row["quantity"] = 0
    elif fault == "number_missing":
        row["quantity"] = None
    elif fault == "number_syntax":
        row["quantity"] = "not-a-number"
    elif fault == "number_nonfinite":
        row["quantity"] = "NaN"
    elif fault == "number_large":
        row["quantity"] = "1E+1000000"
    elif fault == "field_type":
        row["market_id"] = 318
    elif fault == "field_length":
        row["market_id"] = "x" * 2049
    else:
        value["entries"].reverse()
    with pytest.raises(ValueError):
        history_rows(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def test_noncanonical_payload_and_duplicate_financial_identity_are_rejected() -> None:
    payload = history_payload((seed(), trade()), TID)
    with pytest.raises(EconomicHistoryError):
        history_rows(json.dumps(json.loads(payload)).encode())
    value = json.loads(payload)
    value["entries"].append(value["entries"][0])
    with pytest.raises(EconomicHistoryError):
        history_rows(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def test_idempotent_account_source_cannot_change_its_economic_evidence(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "account.sqlite3")
    first = store.append_with_economic_history("first", snapshot(), (seed(),), tournament_id=TID)
    with pytest.raises(StateStoreError, match="source identity conflicts"):
        store.append_with_economic_history(
            "first", snapshot(), (seed(), trade()), tournament_id=TID
        )
    assert store.latest() == first


@pytest.mark.parametrize("fault", ["balance", "positions", "orders", "time"])
def test_malformed_account_snapshot_cannot_accompany_financial_evidence(fault: str) -> None:
    from typing import Any

    kwargs: dict[str, Any] = dict(
        captured_at=OBSERVED, balance=Decimal(100), positions=(), orders=()
    )
    if fault == "balance":
        kwargs["balance"] = Decimal("NaN")
    elif fault == "positions":
        kwargs["positions"] = []
    elif fault == "orders":
        kwargs["orders"] = []
    else:
        kwargs["captured_at"] = "invalid"
    with pytest.raises(StateStoreError):
        AccountSnapshot(**kwargs)
