"""Shared process-local read budget with documented 60-second 429 cooldown."""

import hashlib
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

    def wait(self) -> None:
        # Reserve headroom beneath the documented 100-read/minute standard-key budget.
        with self.lock:
            now = self.clock()
            while self.requests and self.requests[0] <= now - 60:
                self.requests.popleft()
            delay = max(
                0,
                self.blocked_until - now,
                self.requests[0] + 60 - now if len(self.requests) >= 80 else 0,
            )
            if delay:
                self.sleeper(min(60, delay))
                now = self.clock()
                while self.requests and self.requests[0] <= now - 60:
                    self.requests.popleft()
                if now < self.blocked_until or len(self.requests) >= 80:
                    raise RuntimeError("read_budget_clock_or_wait_failure")
            self.requests.append(now)

    def cooldown(self) -> None:
        with self.lock:
            self.blocked_until = max(self.blocked_until, self.clock() + 60)


_LOCK = threading.Lock()
_BUDGETS: dict[str, ReadBudget] = {}


def read_budget(credential: ApiCredential) -> ReadBudget:
    # No credential values are retained as dictionary keys or emitted to logs.
    identity = hashlib.sha256(credential.value.encode()).hexdigest()
    with _LOCK:
        if identity not in _BUDGETS:
            _BUDGETS[identity] = ReadBudget()
        return _BUDGETS[identity]
