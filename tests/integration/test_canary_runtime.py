import asyncio
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import susqali.app.canary_runtime as runtime
from susqali.app.canary_runtime import (
    CanaryCandidate,
    RuntimeEvaluation,
    run_first_canary_session,
)
from susqali.app.canary_startup import CanaryStartupCheck
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Venue
from susqali.execution.canary_plan import FirstCanaryPlan
from susqali.execution.dispatch import SubmissionGate, SubmissionResponse, SubmissionTransport
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore, StoredSnapshot
from susqali.execution.susq_orders import PreparedHttpRequest
from susqali.finance.decision import FinanceDisposition
from susqali.operations.canary_config import load_canary_policy
from susqali.storage.source import exact_json
from tests.contract.test_susq_receipts import response
from tests.integration.test_canary_startup import Reader
from tests.integration.test_first_canary_gate import allow
from tests.integration.test_first_canary_plan import setup
from tests.unit.test_financial_decision import NOW
from tests.unit.test_purchase_ledger import TID, seed


class Timer:
    seconds: float = 0
    ticks: int = 0

    def monotonic(self) -> float:
        return self.seconds

    def clock(self) -> datetime:
        return NOW + timedelta(milliseconds=self.ticks)

    async def sleep(self, duration: float) -> None:
        self.seconds += duration
        self.ticks += 1


def make_candidate(inputs: Any, at: datetime) -> CanaryCandidate:
    return CanaryCandidate(
        inputs,
        Identifier("36"),
        Identifier(TID),
        "b" * 64,
        "c" * 64,
        Decimal(".10"),
        at + timedelta(minutes=1),
    )


def test_receipt_only_refresh_is_not_a_distinct_source_observation(tmp_path: Path) -> None:
    _, kwargs = setup(tmp_path / "template.sqlite3")
    inputs = kwargs["inputs"]
    original = inputs.state
    refreshed = CanonicalMarketState()
    for stream in original.streams:
        assert stream.quote is not None
        refreshed = refreshed.accept_snapshot(
            replace(
                stream.quote,
                received_timestamp=stream.quote.received_timestamp + timedelta(seconds=1),
            )
        )
    assert runtime.source_observation_id(original, inputs.market, inputs.strategy_id) == (
        runtime.source_observation_id(refreshed, inputs.market, inputs.strategy_id)
    )


def test_candidate_io_runs_off_loop_and_evaluation_uses_completion_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments, timer, records = fixture(tmp_path / "session.sqlite3", monkeypatch)
    factory = arguments["candidate_factory"]
    owner = threading.get_ident()

    def candidate(account: StoredSnapshot, at: datetime) -> CanaryCandidate:
        assert threading.get_ident() != owner
        timer.ticks += 1000
        result = factory(account, at)
        assert isinstance(result, CanaryCandidate)
        return result

    arguments.update(candidate_factory=candidate, maximum_cycles=1)
    asyncio.run(run_first_canary_session(**arguments))
    assert records[0].inputs.evaluated_at == timer.clock()


def fixture(
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    new_quotes: bool = False,
    minimum_snapshots: int = 1,
) -> tuple[dict[str, Any], Timer, list[RuntimeEvaluation]]:
    _, kwargs = setup(path)
    template = kwargs["inputs"]
    assert isinstance(template.state, CanonicalMarketState)
    timer = Timer()
    records: list[RuntimeEvaluation] = []

    def startup(
        reader: Any, path: Path, *, clock: Any, allow_sales: bool = False
    ) -> CanaryStartupCheck:
        journal = SQLiteIntentStore(path).all()
        if any(not item.unsent_abandonment_verified for item in journal):
            return CanaryStartupCheck("fresh_linked_account_proof_required")
        account = SQLiteStateStore(path).append_with_economic_history(
            "account-tick-" + str(timer.ticks),
            AccountSnapshot(clock(), Decimal(100000), (), tuple(item.state for item in journal)),
            (replace(seed(), amount=Decimal(100000)),),
            tournament_id=TID,
            proof_scope="linked_one_side_purchase_budget",
        )
        return CanaryStartupCheck(
            "linked_budget_verified_other_live_gates_required", True, 0, account
        )

    monkeypatch.setattr("susqali.app.canary_runtime.check_canary_startup", startup)

    def read_state() -> CanonicalMarketState:
        if not new_quotes:
            state = template.state
            assert isinstance(state, CanonicalMarketState)
            return state
        state = CanonicalMarketState()
        for stream in template.state.streams:
            assert stream.quote is not None
            state = state.accept_snapshot(
                replace(
                    stream.quote,
                    event_id=Identifier(stream.quote.event_id.value + ":" + str(timer.ticks)),
                    event_timestamp=timer.clock(),
                    received_timestamp=timer.clock(),
                )
            )
        return state

    def candidate(account: StoredSnapshot, at: datetime) -> CanaryCandidate:
        inputs = replace(
            template,
            timing_policy=replace(
                template.timing_policy, minimum_distinct_snapshots=minimum_snapshots
            ),
        )
        return make_candidate(inputs, at)

    return (
        dict(
            reader=Reader(),
            path=path,
            policy=kwargs["policy"],
            candidate_factory=candidate,
            read_state=read_state,
            kill_switch=lambda: False,
            record_evaluation=records.append,
            clock=timer.clock,
            monotonic=timer.monotonic,
            sleeper=timer.sleep,
            duration_seconds=60,
            maximum_cycles=3,
        ),
        timer,
        records,
    )


def test_shadow_default_integrates_actual_startup_and_finance_without_reserving(
    tmp_path: Path,
) -> None:
    _, kwargs = setup(tmp_path / "template.sqlite3")
    at = datetime.now(UTC)
    state = CanonicalMarketState()
    for stream in kwargs["inputs"].state.streams:
        assert stream.quote is not None
        state = state.accept_snapshot(
            replace(stream.quote, event_timestamp=at, received_timestamp=at)
        )
    records: list[RuntimeEvaluation] = []
    result = asyncio.run(
        run_first_canary_session(
            Reader(),
            tmp_path / "real-startup.sqlite3",
            load_canary_policy(),
            candidate_factory=lambda account, at: make_candidate(kwargs["inputs"], at),
            read_state=lambda: state,
            kill_switch=lambda: False,
            record_evaluation=records.append,
            clock=lambda: datetime.now(UTC),
            maximum_cycles=1,
        )
    )
    assert result.shadow and not result.live_ready
    assert result.account_checks == result.evaluations == 1 and result.attempts == 0
    assert records[0].inputs.risk_snapshot.free_balance == Decimal(100000)
    assert SQLiteIntentStore(tmp_path / "real-startup.sqlite3").all() == ()


@pytest.mark.parametrize("new_quotes", [False, True])
def test_polling_does_not_invent_distinct_source_confirmations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    new_quotes: bool,
) -> None:
    options, _, records = fixture(
        tmp_path / "shared.sqlite3", monkeypatch, new_quotes=new_quotes, minimum_snapshots=2
    )
    result = asyncio.run(run_first_canary_session(**options))
    assert result.evaluations == 3 and result.attempts == 0
    assert records[0].decision.disposition is not FinanceDisposition.PROPOSE
    assert (records[1].decision.disposition is FinanceDisposition.PROPOSE) is new_quotes
    if not new_quotes:
        assert all(len(record.decision.history.evidence) == 1 for record in records)
        assert len({record.inputs.observation_id for record in records}) == 1


def test_one_simulated_send_then_only_account_recovery_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options, timer, records = fixture(tmp_path / "shared.sqlite3", monkeypatch)
    sends = 0

    def transport(plan: FirstCanaryPlan, gate: SubmissionGate) -> SubmissionTransport:
        def send(request: PreparedHttpRequest) -> SubmissionResponse:
            nonlocal sends
            saved = SQLiteIntentStore(options["path"]).latest(plan.reserved.state.order_id)
            assert saved is not None and saved.state.status is OrderStatus.SUBMITTED
            gate(saved, timer.clock())
            sends += 1
            cmd = saved.command
            assert cmd.limit_price is not None
            return SubmissionResponse(
                200,
                exact_json(
                    response(
                        price=cmd.limit_price.decimal(),
                        quantity=cmd.quantity.units,
                        remainingQuantity=cmd.quantity.units,
                        quantityTraded=0,
                        totalCost=Decimal(0),
                        fillPrice=None,
                    )
                ).encode(),
            )

        return send

    result = asyncio.run(
        run_first_canary_session(
            **options, submission_enabled=True, authority_gate=allow, send_factory=transport
        )
    )
    assert sends == result.attempts == result.evaluations == 1
    assert result.account_checks == 3 and len(records) == 1
    saved = SQLiteIntentStore(options["path"]).all()[0]
    assert saved.state.status is OrderStatus.UNKNOWN and saved.cash_admission is not None
    assert not saved.abandoned_before_submission


@pytest.mark.parametrize("fault", ["deadline", "account", "source"])
def test_final_transport_gate_blocks_changes_after_the_dispatch_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    options, timer, _ = fixture(tmp_path / "shared.sqlite3", monkeypatch)
    state = options["read_state"]()
    options["read_state"] = lambda: state

    def transport(plan: FirstCanaryPlan, gate: SubmissionGate) -> SubmissionTransport:
        def send(request: PreparedHttpRequest) -> SubmissionResponse:
            nonlocal state
            saved = SQLiteIntentStore(options["path"]).latest(plan.reserved.state.order_id)
            assert saved is not None
            if fault == "deadline":
                timer.seconds = 61
            elif fault == "account":
                SQLiteStateStore(options["path"]).append_with_economic_history(
                    "changed-at-http-edge",
                    AccountSnapshot(
                        NOW + timedelta(milliseconds=1), Decimal(100000), (), (saved.state,)
                    ),
                    (replace(seed(), amount=Decimal(100000)),),
                    tournament_id=TID,
                    proof_scope="linked_one_side_purchase_budget",
                )
            else:
                state = state.invalidate_stream(Venue.SUSQ, Identifier("36"))
            gate(saved, timer.clock())
            pytest.fail("changed edge reached HTTP")

        return send

    asyncio.run(
        run_first_canary_session(
            **options, submission_enabled=True, authority_gate=allow, send_factory=transport
        )
    )
    saved = SQLiteIntentStore(options["path"]).all()[0]
    assert saved.state.status is OrderStatus.UNKNOWN
    assert saved.cash_admission is not None and not saved.abandoned_before_submission


def test_audit_failure_halts_before_reservation_or_transport(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options, _, _ = fixture(tmp_path / "shared.sqlite3", monkeypatch)

    def failed(record: RuntimeEvaluation) -> None:
        raise OSError("private-audit-error")

    options["record_evaluation"] = failed
    result = asyncio.run(
        run_first_canary_session(
            **options,
            submission_enabled=True,
            authority_gate=allow,
            send_factory=lambda *_: pytest.fail("audit failure created transport"),
        )
    )
    assert result.reason == "session_error_requires_recovery" and "private" not in repr(result)
    assert SQLiteIntentStore(options["path"]).all() == ()


@pytest.mark.parametrize("during_check", [False, True])
def test_deadline_and_kill_switch_stop_before_planning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    during_check: bool,
) -> None:
    options, timer, records = fixture(tmp_path / "shared.sqlite3", monkeypatch)
    if during_check:

        def delayed(*args: Any, **kwargs: Any) -> CanaryStartupCheck:
            timer.seconds = 61
            return CanaryStartupCheck("unavailable")

        monkeypatch.setattr("susqali.app.canary_runtime.check_canary_startup", delayed)
    else:
        options["kill_switch"] = lambda: True
    result = asyncio.run(run_first_canary_session(**options))
    assert result.evaluations == result.attempts == 0 and not records
    assert result.account_checks == int(during_check)
    assert SQLiteIntentStore(options["path"]).all() == ()


@pytest.mark.parametrize("fault", ["missing_identity", "unused", "unavailable"])
def test_failed_account_or_recovery_never_evaluates_old_cash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    options, _, records = fixture(tmp_path / "shared.sqlite3", monkeypatch)
    reason = {
        "missing_identity": "original_acknowledgement_identity_required",
        "unused": "unsent_reservation_requires_resolution",
        "unavailable": "account_unavailable",
    }[fault]
    monkeypatch.setattr(
        "susqali.app.canary_runtime.check_canary_startup",
        lambda *args, **kwargs: CanaryStartupCheck(reason),
    )
    result = asyncio.run(run_first_canary_session(**options))
    assert result.account_checks == (3 if fault == "unavailable" else 1)
    assert result.evaluations == result.attempts == 0 and not records


@pytest.mark.parametrize(
    "change",
    [
        {"duration_seconds": 0},
        {"duration_seconds": 1801},
        {"duration_seconds": True},
        {"poll_seconds": 1},
        {"maximum_cycles": 0},
        {"maximum_cycles": 121},
        {"submission_enabled": 1},
        {"submission_enabled": True},
    ],
)
def test_invalid_or_missing_live_controls_are_refused_before_account_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
) -> None:
    options, _, _ = fixture(tmp_path / "shared.sqlite3", monkeypatch)
    options.update(change)
    with pytest.raises(ValueError, match="configuration_invalid"):
        asyncio.run(run_first_canary_session(**options))


def test_slow_account_read_keeps_feed_event_loop_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, _, records = fixture(tmp_path / "shared.sqlite3", monkeypatch)
    options["maximum_cycles"] = 1
    started = threading.Event()
    release = threading.Event()

    def slow_startup(*args: Any, **kwargs: Any) -> CanaryStartupCheck:
        started.set()
        assert release.wait(timeout=2), "account read blocked the feed event loop"
        return CanaryStartupCheck("fresh_linked_account_proof_required")

    monkeypatch.setattr(runtime, "check_canary_startup", slow_startup)

    async def feed_and_session() -> runtime.CanarySessionResult:
        task = asyncio.create_task(run_first_canary_session(**options))
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.001)
        assert started.is_set()
        release.set()
        return await task

    result = asyncio.run(feed_and_session())
    assert result.account_checks == 1 and result.evaluations == 0 and not records
