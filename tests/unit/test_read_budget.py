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
    assert first is read_budget(ApiCredential("synthetic-separate-budget"))
    with pytest.raises(RuntimeError, match="credential_invalid"):
        read_budget("invalid")  # type: ignore[arg-type]


def test_broken_wait_or_clock_fails_closed() -> None:
    budget = ReadBudget(clock=lambda: 0, sleeper=lambda _: None)
    budget.cooldown()
    with pytest.raises(RuntimeError):
        budget.wait()


def test_market_wait_releases_lock_and_preserves_account_headroom() -> None:
    now = [0.0]
    reservations: list[bool] = []

    def sleep(delay: float) -> None:
        # A waiting collector must not lock out account or final-send checks.
        reservations.append(budget.try_reserve())
        now[0] += delay

    budget = ReadBudget(clock=lambda: now[0], sleeper=sleep)
    for _ in range(64):
        budget.wait(market_data=True)
    budget.wait(market_data=True)
    assert reservations == [True]
    assert len(budget.requests) == 1


def test_account_headroom_is_bounded_and_invalid_priority_refused() -> None:
    budget = ReadBudget(clock=lambda: 0.0, sleeper=lambda _: None)
    for _ in range(64):
        budget.wait(market_data=True)
    for _ in range(16):
        budget.wait()
    assert not budget.try_reserve()
    with pytest.raises(RuntimeError, match="clock_or_wait_failure"):
        budget.wait()
    with pytest.raises(RuntimeError, match="policy_invalid"):
        budget.wait(market_data=1)  # type: ignore[arg-type]
