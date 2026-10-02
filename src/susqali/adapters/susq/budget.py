"""Shared process-local read budget with documented 60-second 429 cooldown."""

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from susqali.operations.secrets import ApiCredential


@dataclass(slots=True)
class ReadBudget:
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    sleeper: Callable[[float], None] = field(default=time.sleep, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    requests: deque[float] = field(default_factory=deque, repr=False)
    blocked_until: float = 0

    def wait(self, *, market_data: bool = False) -> None:
        # Reserve headroom beneath the documented 100-read/minute standard-key budget.
        if type(market_data) is not bool:
            raise RuntimeError("read_budget_policy_invalid")
        limit = 64 if market_data else 80
        while True:
            with self.lock:
                now = self.clock()
                while self.requests and self.requests[0] <= now - 60:
                    self.requests.popleft()
                delay = max(
                    0,
                    self.blocked_until - now,
                    self.requests[0] + 60 - now if len(self.requests) >= limit else 0,
                )
                if not delay:
                    self.requests.append(now)
                    return
            # Never hold the reservation lock across a sleep. Account reads can
            # use the reserved headroom; send gates can promptly refuse capacity.
            self.sleeper(min(60, delay))
            if self.clock() <= now:
                raise RuntimeError("read_budget_clock_or_wait_failure")

    def cooldown(self) -> None:
        with self.lock:
            self.blocked_until = max(self.blocked_until, self.clock() + 60)

    def try_reserve(self) -> bool:
        """Reserve immediately or refuse; order sends must not wait until stale.

        Do not block behind another reservation. Count writes conservatively in
        this same process-local budget.
        """
        if not self.lock.acquire(blocking=False):
            return False
        try:
            now = self.clock()
            while self.requests and self.requests[0] <= now - 60:
                self.requests.popleft()
            if now < self.blocked_until or len(self.requests) >= 80:
                return False
            self.requests.append(now)
            return True
        finally:
            self.lock.release()


_SHARED_BUDGET = ReadBudget()


def read_budget(credential: ApiCredential) -> ReadBudget:
    # The venue limits the account, not each key. Conservatively share one
    # process budget even when different keys are used; retain no key material.
    # Separate processes still require an external shared limiter.
    if not isinstance(credential, ApiCredential):
        raise RuntimeError("read_budget_credential_invalid")
    return _SHARED_BUDGET
