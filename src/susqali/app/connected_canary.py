"""Supervise durable feed publication and the bounded first-order controller."""

import asyncio
import threading
from collections.abc import Awaitable, Callable

from susqali.app.canary_runtime import CanarySessionResult
from susqali.domain.market_state import CanonicalMarketState


class ConnectedFeedControl:
    """A recording fault permanently revokes this session's feed authority."""

    def __init__(self, kill_switch: Callable[[], bool]) -> None:
        self._lock = threading.Lock()
        self._state = CanonicalMarketState()
        self._fault = False
        self._kill_switch = kill_switch

    def publish(self, state: CanonicalMarketState) -> None:
        if not isinstance(state, CanonicalMarketState):
            self.halt()
            raise ValueError("connected_feed_state_invalid")
        with self._lock:
            if not self._fault:
                self._state = state

    def halt(self) -> None:
        with self._lock:
            self._fault = True
            self._state = CanonicalMarketState()

    def state(self) -> CanonicalMarketState:
        with self._lock:
            return self._state

    def killed(self) -> bool:
        try:
            if self._kill_switch() is not False:
                self.halt()
        except Exception:
            self.halt()
        with self._lock:
            return self._fault


FeedRunner = Callable[
    [Callable[[CanonicalMarketState], None], Callable[[], None]], Awaitable[object]
]
SessionRunner = Callable[
    [Callable[[], CanonicalMarketState], Callable[[], bool]], Awaitable[CanarySessionResult]
]


async def run_connected_canary(
    *,
    feed: FeedRunner,
    session: SessionRunner,
    kill_switch: Callable[[], bool],
) -> CanarySessionResult:
    """Bind capture's durable state/fault callbacks to the first-canary runner.

    The caller supplies the reviewed candidate, audit, account and submission
    dependencies to run_first_canary_session. This supervisor grants no authority.
    Feed failure cancels the controller; controller completion halts and drains
    the feeds. The latch cannot be cleared by a late publication or reconnect.
    """
    control = ConnectedFeedControl(kill_switch)

    async def capture() -> object:
        try:
            return await feed(control.publish, control.halt)
        finally:
            control.halt()

    async def operate(feed_task: asyncio.Task[object]) -> CanarySessionResult:
        try:
            return await session(control.state, control.killed)
        finally:
            control.halt()
            feed_task.cancel()

    async with asyncio.TaskGroup() as group:
        feed_task = group.create_task(capture())
        session_task = group.create_task(operate(feed_task))
    return session_task.result()
