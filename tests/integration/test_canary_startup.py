import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.app.account_probe import probe_account
from susqali.app.canary_startup import check_canary_startup
from susqali.app.cli import main
from susqali.domain.values import Identifier
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import SQLiteStateStore
from susqali.operations.secrets import ApiCredential
from tests.integration.test_atomic_cash_admission import admit, prepare
from tests.integration.test_cancellation_dispatch import opened
from tests.integration.test_durable_order_recovery import (
    CHECKED,
    LOCAL,
    PROVENANCE,
    WitnessReader,
    command,
    setup,
)
from tests.integration.test_seed_account_reconciliation import Opening


class Reader(Opening):
    def __init__(self, *, changed: bool = False, witness: WitnessReader | None = None) -> None:
        super().__init__(changed=changed)
        self.witness = witness
        self.order_reads = 0

    def get_order(
        self, order_id: int, *, fills: bool = False, cursor: str | None = None
    ) -> PublicResponse:
        self.order_reads += 1
        if self.witness is None:
            pytest.fail("no known order should be queried")
        return self.witness.get_order(order_id, fills=fills, cursor=cursor)


def now() -> datetime:
    return datetime.now(UTC)


@pytest.mark.parametrize("allow_sales", [False, True])
def test_fresh_flat_startup_persists_linked_budget_but_never_grants_send_authority(
    tmp_path: Path,
    allow_sales: bool,
) -> None:
    path = tmp_path / "private" / "state.sqlite3"
    reader = Reader()
    result = check_canary_startup(reader, path, clock=now, allow_sales=allow_sales)
    assert result.linked_account_fresh and result.account is not None
    assert result.account.revision == 1 and reader.order_reads == 0
    assert not result.order_submission_available
    assert "100000" not in json.dumps(result.public_summary())
    assert "100000" not in repr(result)
    repeated = check_canary_startup(reader, path, clock=now, allow_sales=allow_sales)
    assert repeated.linked_account_fresh and repeated.account is not None
    assert repeated.account.revision == 2
    assert path.stat().st_mode & 0o777 == 0o600
    if allow_sales:
        assert result.initial_balance == 100000 and result.peak_equity_bound == 100000


def test_failed_new_proof_cannot_reuse_previous_success(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    first = check_canary_startup(Reader(), path, clock=now)
    assert first.linked_account_fresh and first.account is not None
    failed = check_canary_startup(Reader(changed=True), path, clock=now)
    assert not failed.linked_account_fresh and failed.account is None
    assert SQLiteStateStore(path).latest() == first.account


def test_private_account_error_is_suppressed_and_old_snapshot_is_not_ready(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    previous = check_canary_startup(Reader(), path, clock=now)

    class FailedReader(Reader):
        def get(self, *args: Any, **kwargs: Any) -> PublicResponse:
            raise PublicReadError("private credentials")

    result = check_canary_startup(FailedReader(), path, clock=now)
    assert result.reason == "startup_recovery_or_account_unavailable"
    assert not result.linked_account_fresh and result.account is None
    assert "private" not in json.dumps(result.public_summary())
    assert SQLiteStateStore(path).latest() == previous.account


@pytest.mark.parametrize("offset", [-6, 6])
def test_stale_or_future_account_does_not_complete_startup(tmp_path: Path, offset: int) -> None:
    result = check_canary_startup(
        Reader(),
        tmp_path / "state.sqlite3",
        clock=lambda: now() + timedelta(seconds=offset),
    )
    assert not result.linked_account_fresh and result.account is None


def test_fake_success_flag_cannot_reuse_old_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.sqlite3"
    prior = check_canary_startup(Reader(), path, clock=now)
    assert prior.account is not None
    monkeypatch.setattr(
        "susqali.app.canary_startup.probe_account",
        lambda *args, **kwargs: {
            "linked_purchase_budget_verified": True,
            "stable_bracketed_reads": True,
            "purchase_ledger_persisted": True,
            "unresolved_orders": False,
            "purchase_state_revision": prior.account.revision,
        },
    )
    result = check_canary_startup(Reader(), path, clock=now)
    assert not result.linked_account_fresh


def test_unused_reservation_is_never_resent_or_released(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    intents, account = prepare(path)
    saved = admit(intents, account)
    result = check_canary_startup(Reader(), path, clock=now)
    assert result.reason == "unsent_reservation_requires_resolution"
    assert intents.latest(saved.state.order_id) == saved
    assert not result.linked_account_fresh


def test_journal_change_after_new_account_proof_is_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.sqlite3"

    def racing_proof(*args: Any, **kwargs: Any) -> dict[str, object]:
        result = probe_account(*args, **kwargs)
        assert result["linked_purchase_budget_verified"] is True
        SQLiteIntentStore(path).register(
            Identifier("late-reservation"), command(), PROVENANCE, at=now()
        )
        return result

    monkeypatch.setattr("susqali.app.canary_startup.probe_account", racing_proof)
    result = check_canary_startup(Reader(), path, clock=now)
    assert not result.linked_account_fresh and result.account is None
    assert len(SQLiteIntentStore(path).all()) == 1


def test_interrupted_submit_without_identity_halts_before_account_reads(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    intents = setup(path, acknowledged=False)
    reader = Reader()
    result = check_canary_startup(reader, path, clock=lambda: CHECKED)
    current = intents.latest(LOCAL)
    assert current is not None and current.state.status is OrderStatus.UNKNOWN
    assert result.reason == "original_acknowledgement_identity_required"
    assert reader.order_reads == 0 and reader.reads == 0


def test_previously_acknowledged_order_requires_new_scoped_read(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    intents, prior = opened(path)
    reader = Reader(witness=WitnessReader(fault="missing"))
    result = check_canary_startup(reader, path, clock=lambda: CHECKED)
    current = intents.latest(prior.state.order_id)
    assert current is not None and current.state.status is OrderStatus.RECONCILIATION_REQUIRED
    assert current.cash_admission == prior.cash_admission
    assert reader.order_reads == 1 and reader.reads == 0
    assert not result.linked_account_fresh


def test_interrupted_cancel_recovers_before_account_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.sqlite3"
    intents = setup(path)
    reader = Reader(witness=WitnessReader())

    def proof(*args: Any, **kwargs: Any) -> dict[str, object]:
        current = intents.latest(LOCAL)
        assert current is not None and current.state.status is OrderStatus.PARTIALLY_FILLED
        assert reader.order_reads > 0
        return {}

    monkeypatch.setattr("susqali.app.canary_startup.probe_account", proof)
    result = check_canary_startup(reader, path, clock=lambda: CHECKED)
    assert result.recovered_orders == 1 and not result.linked_account_fresh


@pytest.mark.parametrize("changed", [False, True])
def test_startup_cli_is_read_only_and_reports_failed_freshness_as_nonzero(
    tmp_path: Path,
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: bool,
) -> None:
    monkeypatch.chdir(repo_root)
    monkeypatch.setattr(
        "susqali.app.cli.load_aws_api_credential",
        lambda **kwargs: ApiCredential("synthetic-secret"),
    )
    monkeypatch.setattr(
        "susqali.app.cli.TournamentReadTransport", lambda _: Reader(changed=changed)
    )
    result = main(["probe-startup", "--instance-role", "--state", str(tmp_path / "state.sqlite3")])
    assert result == (2 if changed else 0)
    raw = capsys.readouterr().out
    output = json.loads(raw)
    assert output["linked_account_fresh"] is (not changed)
    assert not output["order_submission_available"] and not output["account_reconciled"]
    assert "synthetic-secret" not in raw and "100000" not in raw
