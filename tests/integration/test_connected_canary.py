import asyncio
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from susqali.app.canary_runtime import CanarySessionResult, run_first_canary_session
from susqali.app.canary_startup import CanaryStartupCheck
from susqali.app.connected_canary import ConnectedFeedControl, run_connected_canary
from susqali.domain.market_state import CanonicalMarketState
from susqali.execution.intent_store import SQLiteIntentStore
from tests.integration.test_canary_runtime import fixture
from tests.integration.test_live_journal import event


def ready() -> CanonicalMarketState:
    quote = event().quote
    assert quote is not None
    return CanonicalMarketState().accept_snapshot(quote)


def test_recording_fault_cannot_be_cleared_by_late_publication() -> None:
    control = ConnectedFeedControl(lambda: False)
    control.publish(ready())
    assert control.state() == ready() and not control.killed()
    control.halt()
    control.publish(ready())
    assert control.killed() and control.state() == CanonicalMarketState()


@pytest.mark.parametrize("failure", ["true", "invalid", "exception"])
def test_external_kill_is_fail_closed_and_latched(failure: str) -> None:
    def kill() -> bool:
        if failure == "exception":
            raise OSError("private operator error")
        return True if failure == "true" else None  # type: ignore[return-value]

    control = ConnectedFeedControl(kill)
    control.publish(ready())
    assert control.killed() and not control.state().streams
    control.publish(ready())
    assert control.killed() and not control.state().streams


def test_invalid_publication_halts() -> None:
    control = ConnectedFeedControl(lambda: False)
    with pytest.raises(ValueError, match="connected_feed_state_invalid"):
        control.publish(None)  # type: ignore[arg-type]
    assert control.killed()


def test_controller_completion_halts_and_drains_feed() -> None:
    drained = []

    async def feed(
        publish: Callable[[CanonicalMarketState], None], halt: Callable[[], None]
    ) -> object:
        publish(ready())
        try:
            await asyncio.Event().wait()
        finally:
            drained.append(True)
        return None

    async def session(
        state: Callable[[], CanonicalMarketState], killed: Callable[[], bool]
    ) -> CanarySessionResult:
        assert state() == ready() and not killed()
        return CanarySessionResult("shadow_evaluation", 1, 1, 0, True)

    result = asyncio.run(
        run_connected_canary(feed=feed, session=session, kill_switch=lambda: False)
    )
    assert result.shadow and result.attempts == 0 and drained == [True]


def test_feed_failure_cancels_controller_before_an_attempt() -> None:
    cancelled = []

    async def feed(
        publish: Callable[[CanonicalMarketState], None], halt: Callable[[], None]
    ) -> object:
        publish(ready())
        await asyncio.sleep(0)
        halt()
        raise RuntimeError("synthetic_recording_failure")

    async def session(
        state: Callable[[], CanonicalMarketState], killed: Callable[[], bool]
    ) -> CanarySessionResult:
        try:
            await asyncio.Event().wait()
        finally:
            assert killed() and not state().streams
            cancelled.append(True)
        raise AssertionError("unreachable")

    with pytest.raises(ExceptionGroup):
        asyncio.run(run_connected_canary(feed=feed, session=session, kill_switch=lambda: False))
    assert cancelled == [True]


def test_normal_feed_shutdown_denies_late_controller_send() -> None:
    async def feed(
        publish: Callable[[CanonicalMarketState], None], halt: Callable[[], None]
    ) -> object:
        publish(ready())
        return None

    async def session(
        state: Callable[[], CanonicalMarketState], killed: Callable[[], bool]
    ) -> CanarySessionResult:
        assert killed() and not state().streams
        return CanarySessionResult("kill_switch_not_clear", 0, 0, 0, True)

    result = asyncio.run(
        run_connected_canary(feed=feed, session=session, kill_switch=lambda: False)
    )
    assert result.attempts == 0


def test_supervisor_binds_actual_shadow_controller_without_reservations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments, _, records = fixture(tmp_path / "account.sqlite3", monkeypatch)
    current = arguments.pop("read_state")()
    arguments.pop("kill_switch")
    arguments["maximum_cycles"] = 1
    drained: list[bool] = []

    async def feed(
        publish: Callable[[CanonicalMarketState], None], halt: Callable[[], None]
    ) -> object:
        publish(current)
        try:
            await asyncio.Event().wait()
        finally:
            drained.append(True)
        return None

    async def session(
        state: Callable[[], CanonicalMarketState], killed: Callable[[], bool]
    ) -> CanarySessionResult:
        return await run_first_canary_session(**arguments, read_state=state, kill_switch=killed)

    result = asyncio.run(
        run_connected_canary(feed=feed, session=session, kill_switch=lambda: False)
    )
    assert result.shadow and result.evaluations == 1 and result.attempts == 0
    assert records[0].inputs.state == current and drained == [True]
    assert SQLiteIntentStore(tmp_path / "account.sqlite3").all() == ()


def test_feed_failure_waits_for_inflight_account_writer_to_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments, _, _ = fixture(tmp_path / "account.sqlite3", monkeypatch)
    arguments.pop("read_state")
    arguments.pop("kill_switch")
    started = threading.Event()
    release = threading.Event()
    completed = threading.Event()

    def startup(*args: object, **kwargs: object) -> CanaryStartupCheck:
        started.set()
        assert release.wait(2)
        completed.set()
        return CanaryStartupCheck("fresh_linked_account_proof_required")

    monkeypatch.setattr("susqali.app.canary_runtime.check_canary_startup", startup)

    async def feed(
        publish: Callable[[CanonicalMarketState], None], halt: Callable[[], None]
    ) -> object:
        while not started.is_set():
            await asyncio.sleep(0.001)
        halt()
        raise RuntimeError("synthetic_feed_failure")

    async def session(
        state: Callable[[], CanonicalMarketState], killed: Callable[[], bool]
    ) -> CanarySessionResult:
        return await run_first_canary_session(**arguments, read_state=state, kill_switch=killed)

    async def run() -> None:
        task = asyncio.create_task(
            run_connected_canary(feed=feed, session=session, kill_switch=lambda: False)
        )
        while not started.is_set():
            await asyncio.sleep(0.001)
        await asyncio.sleep(0.01)
        assert not task.done() and not completed.is_set()
        release.set()
        with pytest.raises(ExceptionGroup):
            await task
        assert completed.is_set()

    asyncio.run(run())
