import pytest

from susqali.adapters.susq.budget import ReadBudget, read_budget
from susqali.operations.secrets import ApiCredential


def test_shared_read_budget_and_429_cooldown_are_bounded() -> None:
    now = [0.0]
    waits: list[float] = []

    def sleep(delay: float) -> None:
        waits.append(delay)
        now[0] += delay

    budget = ReadBudget(clock=lambda: now[0], sleeper=sleep)
    for _ in range(80):
        budget.wait()
    assert not waits
    budget.wait()
    assert waits == [60] and len(budget.requests) == 1
    budget.cooldown()
    budget.wait()
    assert waits == [60, 60]
    first = read_budget(ApiCredential("synthetic-shared-budget"))
    assert first is read_budget(ApiCredential("synthetic-shared-budget"))
    assert first is not read_budget(ApiCredential("synthetic-separate-budget"))


def test_broken_wait_or_clock_fails_closed() -> None:
    budget = ReadBudget(clock=lambda: 0, sleeper=lambda _: None)
    budget.cooldown()
    with pytest.raises(RuntimeError):
        budget.wait()
