import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from susqali.app.canary_runtime import run_first_canary_session
from susqali.domain.market_state import CanonicalMarketState
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.finance.decision import evaluate_financial_decision
from susqali.finance.recording import (
    MAXIMUM_RECORD_BYTES,
    DecisionRecordingError,
    RuntimeEvaluation,
    decode_evaluation,
    encode_evaluation,
)
from susqali.storage.decisions import DecisionJournal, DecisionJournalError
from tests.integration.test_canary_runtime import fixture
from tests.unit.test_financial_decision import request

CODE = "a" * 40


def evaluation(**changes: Any) -> RuntimeEvaluation:
    inputs = replace(request(), **changes)
    return RuntimeEvaluation(
        inputs, evaluate_financial_decision(inputs), 1, "b" * 64, "c" * 64, "d" * 64
    )


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"mapping_approved": False},
        {"account_reconciled": False},
        {"has_conflicting_order": True},
    ],
)
def test_exact_inputs_and_full_replayed_decision_survive_restart_and_backup(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    record = evaluation(**changes)
    journal = DecisionJournal(tmp_path / "private" / "decisions.sqlite3", code_revision=CODE)
    journal.record(record)
    restored = DecisionJournal(journal.path, code_revision=CODE)
    assert restored.replay()[0] == (record,)
    assert encode_evaluation(record, code_revision=CODE) == encode_evaluation(
        decode_evaluation(encode_evaluation(record, code_revision=CODE), code_revision=CODE),
        code_revision=CODE,
    )
    destination = tmp_path / "backup.sqlite3"
    assert len(journal.backup(destination)) == 64
    assert DecisionJournal(destination, code_revision=CODE).replay() == restored.replay()
    assert os.stat(journal.path).st_mode & 0o777 == 0o600
    assert os.stat(journal.path.parent).st_mode & 0o777 == 0o700
    assert os.stat(destination).st_mode & 0o777 == 0o600


@pytest.mark.parametrize("fault", ["revision", "payload", "prior", "digest", "delete"])
def test_damaged_chain_refuses_restart_replay_and_new_writes(tmp_path: Path, fault: str) -> None:
    journal = DecisionJournal(tmp_path / "decisions.sqlite3", code_revision=CODE)
    record = evaluation()
    journal.record(record)
    journal.record(replace(record, account_revision=2))
    with closing(sqlite3.connect(journal.path)) as connection:
        if fault == "delete":
            connection.execute("DELETE FROM decision_events WHERE revision=1")
        else:
            value = 4 if fault == "revision" else (b"invalid" if fault == "payload" else "f" * 64)
            connection.execute(f"UPDATE decision_events SET {fault}=? WHERE revision=1", (value,))
        connection.commit()
    with pytest.raises(DecisionJournalError):
        journal.replay()
    with pytest.raises(DecisionJournalError):
        journal.record(record)
    with pytest.raises(DecisionJournalError):
        DecisionJournal(journal.path, code_revision=CODE)


@pytest.mark.parametrize(
    "fault",
    ["version", "code", "hash", "account", "float", "bool", "unknown", "missing", "decision"],
)
def test_invalid_schema_or_changed_financial_result_is_rejected(fault: str) -> None:
    raw = json.loads(encode_evaluation(evaluation(), code_revision=CODE))
    if fault == "version":
        raw["schema_version"] = True
    elif fault == "code":
        raw["code_revision"] = "f" * 40
    elif fault == "hash":
        raw["mapping_hash"] = "not-a-hash"
    elif fault == "account":
        raw["account_revision"] = 0
    elif fault == "float":
        raw["inputs"]["risk_snapshot"]["free_balance"] = 100000.0
    elif fault == "bool":
        raw["inputs"]["mapping_approved"] = 1
    elif fault == "unknown":
        raw["inputs"]["run_arbitrary_code"] = "secret-canary"
    elif fault == "missing":
        del raw["inputs"]["kelly_fraction"]
    else:
        raw["decision"]["disposition"] = "reject"
    payload = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(DecisionRecordingError) as error:
        decode_evaluation(payload, code_revision=CODE)
    assert "secret-canary" not in str(error.value)


def test_duplicate_fields_noncanonical_and_oversized_payloads_are_rejected() -> None:
    payload = encode_evaluation(evaluation(), code_revision=CODE)
    bad = [
        b'{"schema_version":1,"schema_version":1}',
        payload + b" ",
        b" " * (MAXIMUM_RECORD_BYTES + 1),
        b'{"schema_version":NaN}',
    ]
    for raw in bad:
        with pytest.raises(DecisionRecordingError):
            decode_evaluation(raw, code_revision=CODE)


def test_false_recorded_decision_and_other_code_revision_cannot_be_accepted(tmp_path: Path) -> None:
    original = evaluation()
    false = replace(original, decision=evaluation(mapping_approved=False).decision)
    journal = DecisionJournal(tmp_path / "decisions.sqlite3", code_revision=CODE)
    with pytest.raises(DecisionJournalError):
        journal.record(false)
    assert not journal.replay()[0]
    journal.record(original)
    with pytest.raises(DecisionJournalError):
        DecisionJournal(journal.path, code_revision="e" * 40)


def test_capacity_time_regression_and_existing_backup_fail_closed(tmp_path: Path) -> None:
    journal = DecisionJournal(tmp_path / "decisions.sqlite3", code_revision=CODE, maximum_records=1)
    original = evaluation()
    journal.record(original)
    with pytest.raises(DecisionJournalError, match="capacity"):
        journal.record(original)
    assert journal.replay()[0] == (original,)
    journal.maximum_records = 2
    earlier = evaluation(evaluated_at=original.inputs.evaluated_at - timedelta(seconds=1))
    with pytest.raises(DecisionJournalError, match="time_regressed"):
        journal.record(earlier)
    journal.maximum_bytes = 10000
    with pytest.raises(DecisionJournalError, match="capacity"):
        journal.record(original)
    destination = tmp_path / "existing.sqlite3"
    destination.write_bytes(b"keep-existing")
    with pytest.raises(DecisionJournalError, match="destination_exists"):
        journal.backup(destination)
    assert destination.read_bytes() == b"keep-existing"


def test_runtime_uses_private_durable_recorder_in_shadow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, _, _ = fixture(tmp_path / "account.sqlite3", monkeypatch)
    journal = DecisionJournal(tmp_path / "decisions.sqlite3", code_revision=CODE)
    options["record_evaluation"] = journal.record
    result = asyncio.run(run_first_canary_session(**options))
    assert result.evaluations == 3 and result.attempts == 0
    records, digest = DecisionJournal(journal.path, code_revision=CODE).replay()
    assert len(records) == 3 and len(digest) == 64
    assert records[-1].inputs.decision_history == records[-2].decision.history
    assert not SQLiteIntentStore(options["path"]).all()


def test_failed_durable_commit_blocks_runtime_before_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, _, _ = fixture(tmp_path / "account.sqlite3", monkeypatch)
    journal = DecisionJournal(tmp_path / "decisions.sqlite3", code_revision=CODE)
    options["record_evaluation"] = journal.record
    options["submission_enabled"] = True
    options["authority_gate"] = lambda saved, at: None

    def no_send(*args: Any) -> Any:
        raise AssertionError("send factory must not be reached")

    options["send_factory"] = no_send

    def failed_write() -> Any:
        raise sqlite3.OperationalError("secret-canary")

    monkeypatch.setattr(journal, "_connect", failed_write)
    result = asyncio.run(run_first_canary_session(**options))
    assert result.reason == "session_error_requires_recovery"
    assert result.evaluations == result.attempts == 0
    assert not SQLiteIntentStore(options["path"]).all()
    assert "secret-canary" not in repr(result)


@pytest.mark.parametrize("after_commit", [False, True])
def test_commit_interruption_never_reserves_or_sends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_commit: bool
) -> None:
    options, _, _ = fixture(tmp_path / "account.sqlite3", monkeypatch)
    journal = DecisionJournal(tmp_path / "decisions.sqlite3", code_revision=CODE)

    class InterruptedCommit(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            if sql == "COMMIT":
                if after_commit:
                    super().execute(sql, parameters)
                raise OSError("secret-canary")
            return super().execute(sql, parameters)

    monkeypatch.setattr(
        journal,
        "_connect",
        lambda: sqlite3.connect(journal.path, isolation_level=None, factory=InterruptedCommit),
    )
    options["record_evaluation"] = journal.record
    result = asyncio.run(run_first_canary_session(**options))
    assert result.reason == "session_error_requires_recovery"
    assert result.evaluations == result.attempts == 0
    assert len(journal.replay()[0]) == int(after_commit)
    assert not SQLiteIntentStore(options["path"]).all()


def test_saved_decision_replays_in_a_fresh_python_process(tmp_path: Path) -> None:
    journal = DecisionJournal(tmp_path / "decisions.sqlite3", code_revision=CODE)
    journal.record(evaluation())
    expected = journal.replay()[1]
    script = (
        "from pathlib import Path; import sys; "
        "from susqali.storage.decisions import DecisionJournal; "
        "records, digest = DecisionJournal(Path(sys.argv[1]), "
        "code_revision=sys.argv[2]).replay(); assert len(records) == 1; print(digest)"
    )
    checked = subprocess.run(
        [sys.executable, "-c", script, str(journal.path), CODE],
        check=True,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert checked.stdout.strip() == expected


def test_unrelated_market_books_do_not_change_or_inflate_a_saved_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, _, records = fixture(tmp_path / "account.sqlite3", monkeypatch)
    target = options["read_state"]()
    stream = target.streams[0]
    assert stream.quote is not None
    unrelated_market = replace(stream.market, jurisdiction="GA")
    unrelated = replace(
        stream.quote,
        market=unrelated_market,
        venue_market_id=replace(stream.quote.venue_market_id, value="unrelated-market"),
    )
    whole_state = CanonicalMarketState(target.streams).accept_snapshot(unrelated)
    options["read_state"] = lambda: whole_state
    options["maximum_cycles"] = 1
    result = asyncio.run(run_first_canary_session(**options))
    assert result.evaluations == 1
    assert records[0].inputs.state == target
    assert (
        evaluate_financial_decision(replace(records[0].inputs, state=whole_state))
        == records[0].decision
    )
