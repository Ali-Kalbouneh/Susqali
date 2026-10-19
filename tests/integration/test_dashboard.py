import hashlib
import io
import json
import sqlite3
import subprocess
import threading
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from scripts import monitor_bot
from susqali.domain.values import Identifier
from susqali.execution.canary_plan import prepare_first_canary
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.state_store import SQLiteStateStore
from susqali.operations.dashboard import _account, _connect, render_dashboard, worker_snapshot
from susqali.storage.decisions import DecisionJournal
from tests.integration.test_decision_journal import CODE, evaluation
from tests.integration.test_first_canary_plan import setup
from tests.unit.test_financial_decision import NOW
from tests.unit.test_purchase_ledger import TID, seed


def services(monkeypatch: pytest.MonkeyPatch, state: str = "active") -> None:
    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, state + "\n", "")

    monkeypatch.setattr("susqali.operations.dashboard.subprocess.run", run)


def root_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "live-ececbfe"
    setup(root / "account.sqlite3")
    journal = DecisionJournal(root / "decisions-example.sqlite3", code_revision=CODE)
    journal.record(evaluation())
    return root


def test_reads_current_wal_without_writing_or_initializing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = root_fixture(tmp_path)
    services(monkeypatch)
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.glob("*.sqlite3")}
    # An open write transaction must not prevent the observer reading committed data.
    with closing(sqlite3.connect(root / "account.sqlite3")) as writer:
        writer.execute("BEGIN IMMEDIATE")
        snapshot = worker_snapshot(tmp_path)
        assert snapshot["errors"] == []
        assert snapshot["account"]["cash"] == "100000"
        assert snapshot["account"]["available"] == "100000"
        assert snapshot["account"]["open_count"] == 0
        assert snapshot["decisions"][0]["release"] == CODE[:7]
        assert len(snapshot["feeds"]) == 3
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.glob("*.sqlite3")}
    assert before == after
    with (
        closing(_connect(root / "account.sqlite3")) as reader,
        pytest.raises(sqlite3.OperationalError),
    ):
        reader.execute("DELETE FROM account_snapshots")


def test_new_unknown_intent_not_hidden_by_older_account_snapshot(tmp_path: Path) -> None:
    root = tmp_path / "live-ececbfe"
    store, options = setup(root / "account.sqlite3")
    plan = prepare_first_canary(store=store, **options)
    intent = plan.reserved
    submitted = store.event(
        intent.state.order_id,
        Identifier("submit"),
        OrderEvent(OrderEventKind.SUBMIT),
        at=NOW,
        expected_revision=intent.revision,
    )
    store.event(
        intent.state.order_id,
        Identifier("timeout"),
        OrderEvent(OrderEventKind.SUBMIT_TIMEOUT),
        at=NOW,
        expected_revision=submitted.revision,
    )
    account = _account(root)
    assert account["journal_matches_snapshot"] is False
    assert account["available"] is None
    assert account["open_count"] == 1
    assert account["orders"][0]["status"] == "unknown"
    assert Decimal(account["reserved"]) > 0
    assert account["orders"][0]["action"] == "buy"


def test_cash_trade_scope_and_sell_decisions_are_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from susqali.finance.decision import evaluate_financial_decision
    from susqali.finance.recording import RuntimeEvaluation
    from tests.unit.test_position_exits import exit_request

    root = root_fixture(tmp_path)
    states = SQLiteStateStore(root / "account.sqlite3")
    prior = states.latest()
    assert prior is not None
    states.append_with_economic_history(
        "sales-proof",
        prior.snapshot,
        (replace(seed(), amount=Decimal(100000)),),
        tournament_id=TID,
        proof_scope="linked_cash_trades",
    )
    assert _account(root)["available"] == "100000"
    inputs = exit_request()
    record = RuntimeEvaluation(
        inputs, evaluate_financial_decision(inputs), 2, "b" * 64, "c" * 64, "d" * 64
    )
    DecisionJournal(root / "decisions-example.sqlite3", code_revision=CODE).record(record)
    services(monkeypatch)
    snapshot = worker_snapshot(tmp_path)
    assert any(d["action"] == "sell" for d in snapshot["decisions"])
    assert "o.action" in render_dashboard(snapshot)


def test_acknowledgement_replaces_same_local_order_from_account(tmp_path: Path) -> None:
    root = tmp_path / "live-ececbfe"
    store, options = setup(root / "account.sqlite3")
    plan = prepare_first_canary(store=store, **options)
    intent = plan.reserved
    sent = store.claim_submission(
        intent.state.order_id, at=NOW + timedelta(milliseconds=2), expected_revision=intent.revision
    )
    state = SQLiteStateStore(root / "account.sqlite3")
    prior = state.latest()
    assert prior is not None
    state.append_with_economic_history(
        "before-send",
        replace(prior.snapshot, captured_at=NOW + timedelta(milliseconds=1), orders=(sent.state,)),
        (replace(seed(), amount=Decimal(100000)),),
        tournament_id=TID,
        proof_scope="linked_one_side_purchase_budget",
    )

    store.event(
        intent.state.order_id,
        Identifier("ack"),
        OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("88")),
        at=NOW + timedelta(milliseconds=3),
        expected_revision=sent.revision,
    )
    account = _account(root)
    assert len(account["orders"]) == 1
    assert account["orders"][0]["id"] == "88"
    assert account["orders"][0]["status"] == OrderStatus.ACKNOWLEDGED.value
    assert account["available"] is None


@pytest.mark.parametrize("fault", ["missing", "account", "decision", "symlink"])
def test_missing_corrupt_or_symlinked_evidence_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    services(monkeypatch)
    if fault != "missing":
        root = root_fixture(tmp_path)
        path = root / (
            "account.sqlite3" if fault in {"account", "symlink"} else "decisions-example.sqlite3"
        )
        if fault == "symlink":
            saved = root / "saved.sqlite3"
            path.rename(saved)
            path.symlink_to(saved)
        else:
            with closing(sqlite3.connect(path)) as db:
                table = "account_snapshots" if fault == "account" else "decision_events"
                db.execute(f"UPDATE {table} SET payload=?", (b"corrupt",))
                db.commit()
    snapshot = worker_snapshot(tmp_path)
    assert snapshot["errors"]
    assert "corrupt" not in json.dumps(snapshot)
    if fault == "missing":
        assert not list(tmp_path.iterdir())


def test_private_atomic_output_and_html_injection(tmp_path: Path) -> None:
    snapshot: dict[str, Any] = {
        "captured_at": "</script><script>alert(1)</script>",
        "account": None,
        "services": {},
        "decisions": [],
        "feeds": [],
        "errors": [],
    }
    page = render_dashboard(snapshot)
    assert "</script><script>alert" not in page
    assert "\\u003c/script>" in page
    assert "MONITOR STALE" in page
    output = tmp_path / "private" / "index.html"
    monitor_bot.write_page(output, snapshot)
    assert output.stat().st_mode & 0o777 == 0o600
    assert output.parent.stat().st_mode & 0o777 == 0o700
    output.unlink()
    output.symlink_to(tmp_path / "target")
    with pytest.raises(monitor_bot.MonitorError):
        monitor_bot.write_page(output, snapshot)
    assert not (tmp_path / "target").exists()


def test_failed_refresh_preserves_old_timestamp_and_explains_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: Any) -> dict[str, Any]:
        raise monitor_bot.MonitorError("AWS unavailable")

    monkeypatch.setattr(monitor_bot, "fetch_snapshot", fail)
    output = tmp_path / "monitor.html"
    assert monitor_bot.main(["--once", "--output", str(output)]) == 1
    assert "AWS unavailable" in output.read_text()
    assert "worker unavailable" in output.read_text()


def test_remote_transport_projects_in_memory_and_handles_pending_invocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    responses: Iterator[dict[str, Any]] = iter(
        [
            {"Command": {"CommandId": "example"}},
            {"Status": "Pending"},
            {"Status": "Success", "StandardOutputContent": '{"schema_version":1}'},
        ]
    )

    def aws(arguments: list[str], profile: str, region: str) -> dict[str, Any]:
        calls.append(arguments)
        return next(responses)

    monkeypatch.setattr(monitor_bot, "_aws", aws)
    monkeypatch.setattr("scripts.monitor_bot.time.sleep", lambda seconds: None)
    assert monitor_bot.fetch_snapshot("worker", "Susqali", "us-east-2") == {"schema_version": 1}
    parameters = json.loads(calls[0][-1])
    command = parameters["commands"][0]
    assert command.startswith("sudo -u susqali ")
    assert "worker_snapshot" in command
    assert "run-bot" not in command
    assert len(calls) == 3


@pytest.mark.parametrize("status", ["Failed", "Success"])
def test_remote_failure_or_truncated_output_is_not_a_fresh_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    responses: Iterator[dict[str, Any]] = iter(
        [
            {"Command": {"CommandId": "example"}},
            {"Status": status, "StandardOutputContent": '{"schema_version":'},
        ]
    )
    monkeypatch.setattr(monitor_bot, "_aws", lambda *args: next(responses))
    monkeypatch.setattr("scripts.monitor_bot.time.sleep", lambda seconds: None)
    with pytest.raises(monitor_bot.MonitorError):
        monitor_bot.fetch_snapshot("worker", "Susqali", "us-east-2")


def test_aws_failures_never_echo_private_stdout_or_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "scripts.monitor_bot.subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 1, "private", "secret"),
    )
    with pytest.raises(monitor_bot.MonitorError) as error:
        monitor_bot._aws(["ssm", "send-command"], "Susqali", "us-east-2")
    assert "private" not in str(error.value)
    assert "secret" not in str(error.value)


def test_kill_switch_only_sends_fixed_halt_and_stop_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def aws(arguments: list[str], *args: str) -> dict[str, Any]:
        calls.append(arguments)
        return {"Command": {"CommandId": "stop-example"}}

    monkeypatch.setattr(monitor_bot, "_aws", aws)
    assert monitor_bot.request_halt("worker", "Susqali", "us-east-2") == "stop-example"
    parameters = json.loads(calls[0][-1])
    command = parameters["commands"][0]
    assert command.count("/HALT") == 2
    assert "systemctl stop susqali-first-live-stage.service susqali-trading.service" in command
    assert "start" not in command
    assert "run-bot" not in command


def test_local_control_rejects_cross_origin_requests_and_requires_secret_token() -> None:
    server = object.__new__(monitor_bot.DashboardServer)
    server.server_port = 8765
    server.origin = "http://127.0.0.1:8765"
    server.token = "test-only-token"
    server.snapshot = None
    server.kill_request = "idle"
    server.lock = threading.Lock()
    called = threading.Event()
    server.halt = called.set  # type: ignore[method-assign]
    host = "127.0.0.1:8765"

    class Connection:
        def __init__(self, raw: bytes) -> None:
            self.input = io.BytesIO(raw)
            self.output = bytearray()

        def makefile(self, *args: Any) -> io.BytesIO:
            return self.input

        def sendall(self, data: bytes) -> None:
            self.output.extend(data)

    def request(method: str, path: str, headers: dict[str, str]) -> tuple[int, bytes]:
        headers = {"Content-Length": "0", **headers}
        lines = [f"{method} {path} HTTP/1.0", *[f"{k}: {v}" for k, v in headers.items()]]
        connection = Connection(("\r\n".join(lines) + "\r\n\r\n").encode())
        monitor_bot.DashboardHandler(connection, ("127.0.0.1", 1234), server)  # type: ignore[arg-type]
        response, payload = bytes(connection.output).split(b"\r\n\r\n", 1)
        return int(response.split()[1]), payload

    assert request("GET", "/", {"Host": host})[0] == 503
    server.update(
        {
            "captured_at": NOW.isoformat(),
            "services": {},
            "errors": [],
            "account": None,
            "decisions": [],
            "feeds": [],
        }
    )
    status, page = request("GET", "/", {"Host": host})
    assert status == 200
    assert server.token.encode() in page
    valid = {"Host": host, "Origin": server.origin, "X-Susqali-Control": server.token}
    for headers in (
        dict(valid, Origin="https://attacker.example"),
        dict(valid, Host="attacker.example"),
        {"Host": host, "Origin": server.origin},
        dict(valid, **{"X-Susqali-Control": "wrong"}),
    ):
        assert request("POST", "/halt", headers)[0] == 403
        assert not called.is_set()
    assert request("GET", "/halt", valid)[0] == 404
    assert request("POST", "/resume", valid)[0] == 403
    assert request("POST", "/halt", valid)[0] == 202
    assert called.wait(2)
    assert server.kill_request == "requested"
    # A submitted request alone must not claim successful stopping.
    server.update(
        {
            "services": {"susqali-first-live-stage.service": "active"},
            "halt_files": {"live-ececbfe": True, "trading": True},
        }
    )
    assert server.kill_request == "requested"
    server.update(
        {
            "services": {
                "susqali-first-live-stage.service": "inactive",
                "susqali-trading.service": "inactive",
            },
            "halt_files": {"live-ececbfe": True, "trading": True},
        }
    )
    assert server.kill_request == "confirmed"
    server.update({"services": {"susqali-first-live-stage.service": "active"}, "halt_files": {}})
    assert server.kill_request == "unconfirmed"
    # Hosted mode trusts only the local authentication proxy's overwritten role.
    server.worker = True
    assert request("GET", "/", {"Host": host})[0] == 403
    status, viewer = request("GET", "/", {"Host": host, "X-Susqali-Role": "viewer"})
    assert status == 200
    assert server.token.encode() not in viewer
    assert request("POST", "/halt", dict(valid, **{"X-Susqali-Role": "viewer"}))[0] == 403
    status, owner = request("GET", "/", {"Host": host, "X-Susqali-Role": "owner"})
    assert status == 200
    assert server.token.encode() in owner


def test_successful_stop_command_still_needs_observed_halt_and_service_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = object.__new__(monitor_bot.DashboardServer)
    server.instance, server.profile, server.region = "worker", "Susqali", "us-east-2"
    server.lock = threading.Lock()
    server.kill_request = "requested"
    monkeypatch.setattr(monitor_bot, "request_halt", lambda *args: "test-command")
    monkeypatch.setattr("scripts.monitor_bot.time.sleep", lambda seconds: None)
    results: Iterator[dict[str, Any]] = iter([{"Status": "Pending"}, {"Status": "Success"}])
    monkeypatch.setattr(monitor_bot, "_aws", lambda *args: next(results))
    server.halt()
    assert server.kill_request == "requested"
    server.update(
        {
            "services": {
                "susqali-first-live-stage.service": "inactive",
                "susqali-trading.service": "inactive",
            },
            "halt_files": {},
        }
    )
    assert server.kill_request == "requested"


def test_failed_stop_request_never_claims_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    server = object.__new__(monitor_bot.DashboardServer)
    server.instance, server.profile, server.region = "worker", "Susqali", "us-east-2"
    server.lock = threading.Lock()
    server.kill_request = "requested"

    def fail(*args: Any) -> str:
        raise monitor_bot.MonitorError("failed")

    monkeypatch.setattr(monitor_bot, "request_halt", fail)
    server.halt()
    assert server.kill_request == "failed"


def test_worker_stop_uses_only_fixed_privileged_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    server = object.__new__(monitor_bot.DashboardServer)
    server.worker = True
    server.kill_request = "requested"
    server.lock = threading.Lock()
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr("scripts.monitor_bot.subprocess.run", run)
    server.halt()
    assert commands == [["sudo", "-n", "/usr/local/sbin/susqali-dashboard-halt"]]
    assert server.kill_request == "requested"
