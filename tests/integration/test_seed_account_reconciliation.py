import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.adapters.susq.readonly import SusqContractError
from susqali.app.account_probe import probe_account
from susqali.app.cli import main
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore, StateStoreError
from tests.contract.test_susq_account import encoded
from tests.contract.test_susq_economic import EconomicReader, page, transaction


class Opening(EconomicReader):
    def __init__(self, *, changed: bool = False, future: bool = False) -> None:
        super().__init__()
        self.changed, self.future = changed, future
        self.reads = 0

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        if endpoint is TournamentEndpoint.TRANSACTIONS:
            self.reads += 1
            row = transaction()
            row.update(event_type="deposit", transactionType="OPENING_BALANCE", amount=100000)
            if self.changed and self.reads > 1:
                row["amount"] -= 1
            if self.future:
                row["createdAt"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
            return PublicResponse(200, encoded(page([row])))
        return super().get(endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor)


def test_opening_ledger_reconciles_to_reported_state_and_survives_fresh_store(
    tmp_path: Path,
) -> None:
    path = tmp_path / "private-account" / "seed.sqlite3"
    result = probe_account(
        Opening(), economic=True, parallel=True, seed_store=SQLiteStateStore(path)
    )
    assert result["account_reconciled"] and result["seed_state_persisted"]
    assert result["reconciliation_scope"] == "flat_seed_only"
    assert result["atomic_account_witness_available"] is False
    assert result["order_submission_available"] is False
    assert "100000" not in json.dumps(result) and "synthetic-event" not in json.dumps(result)
    restored = SQLiteStateStore(path).latest()
    assert restored is not None and restored.snapshot.balance == Decimal(100000)
    assert not restored.snapshot.positions and not restored.snapshot.orders
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    repeated = probe_account(
        Opening(), economic=True, parallel=True, seed_store=SQLiteStateStore(path)
    )
    assert repeated["account_reconciled"] and repeated["seed_state_revision"] == 2


@pytest.mark.parametrize(
    "kind", ["empty_ledger", "fee", "changed", "future", "prior_mismatch", "corrupt"]
)
def test_incomplete_or_conflicting_seed_proof_cannot_overwrite_state(
    tmp_path: Path, kind: str
) -> None:
    store = SQLiteStateStore(tmp_path / "state.sqlite3")
    reader: EconomicReader = Opening(changed=kind == "changed", future=kind == "future")
    if kind == "empty_ledger":
        reader = EconomicReader()
    elif kind == "fee":
        reader = EconomicReader(nonempty=True)
    elif kind in ("prior_mismatch", "corrupt"):
        initial = AccountSnapshot(datetime.now(UTC) - timedelta(days=1), Decimal(1), (), ())
        store.append("previous", initial)
        if kind == "corrupt":
            with closing(sqlite3.connect(tmp_path / "state.sqlite3")) as connection:
                connection.execute("UPDATE account_snapshots SET sha256='corrupt'")
                connection.commit()
    if kind == "corrupt":
        with pytest.raises(StateStoreError):
            probe_account(reader, economic=True, seed_store=store)
    else:
        result = probe_account(reader, economic=True, seed_store=store)
        assert result["account_reconciled"] is False and result["seed_state_persisted"] is False
        current = store.latest()
        assert (
            current is None
            if kind != "prior_mismatch"
            else current is not None and current.revision == 1
        )
    with pytest.raises(SusqContractError):
        probe_account(reader, seed_store=store)


def test_durable_account_path_refuses_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real.sqlite3"
    SQLiteStateStore(real)
    link = tmp_path / "link.sqlite3"
    link.symlink_to(real)
    with pytest.raises(StateStoreError):
        SQLiteStateStore(link)


def test_seed_cli_requires_explicit_state_and_economic_reads_before_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(**_: object) -> object:
        raise AssertionError("credentials must not be read")

    monkeypatch.setattr("susqali.app.cli.load_aws_api_credential", forbidden)
    for arguments in (
        ["--reconcile-initial"],
        ["--state", "state.sqlite3"],
        ["--reconcile-initial", "--economic"],
    ):
        assert main(["probe-account", *arguments]) == 2
        assert "credentials" not in capsys.readouterr().out
