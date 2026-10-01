import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from susqali.domain.values import Venue
from susqali.execution.state_store import SQLiteStateStore
from susqali.simulation.bot import simulate_bot_step
from susqali.simulation.fills import FillStatus
from tests.integration.test_financial_pipeline import (
    normalized_three_venue_snapshot,
    replay_request,
)


def test_financial_decision_fill_accounting_and_restart_are_deterministic(
    tmp_path: Path, repo_root: Path
) -> None:
    state = normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
    request = replay_request(state)
    first = simulate_bot_step(request, starting_balance=Decimal("100000"))
    second = simulate_bot_step(request, starting_balance=Decimal("100000"))

    assert first == second
    assert first.fill is not None and first.fill.status is FillStatus.COMPLETE
    assert first.fill.execution_price is not None
    assert first.order_state is not None
    assert first.order_state.filled_quantity.units == 10
    assert first.account.balance == Decimal("99995.000000")
    assert first.account.positions[0].quantity == Decimal(10)
    assert [pnl for _, pnl in first.gross_scenario_pnl] == [
        Decimal("-5.000000"),
        Decimal("5.000000"),
    ]
    baseline = json.loads((repo_root / "tests/baselines/bot-simulation-v1.json").read_text())
    assert {
        "decision": first.decision.disposition.value,
        "order_id": first.order_state.order_id.value,
        "status": first.order_state.status.value,
        "filled": first.order_state.filled_quantity.units,
        "execution_price": str(first.fill.execution_price.decimal()),
        "ending_balance": str(first.account.balance),
        "gross_scenario_pnl": [str(pnl) for _, pnl in first.gross_scenario_pnl],
    } == baseline["expected"]

    child_script = """
import json
from decimal import Decimal
from susqali.domain.values import Venue
from susqali.simulation.bot import simulate_bot_step
from tests.integration.test_financial_pipeline import (
    normalized_three_venue_snapshot,
    replay_request,
)
state = normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
run = simulate_bot_step(replay_request(state), starting_balance=Decimal('100000'))
print(json.dumps({
    'ending_balance': str(run.account.balance),
    'order_id': run.order_state.order_id.value,
    'gross_scenario_pnl': [str(value) for _, value in run.gross_scenario_pnl],
}, sort_keys=True))
"""
    process = subprocess.run(
        [sys.executable, "-c", child_script],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(process.stdout) == {
        "ending_balance": baseline["expected"]["ending_balance"],
        "order_id": baseline["expected"]["order_id"],
        "gross_scenario_pnl": baseline["expected"]["gross_scenario_pnl"],
    }

    store = SQLiteStateStore(tmp_path / "simulation.sqlite3")
    saved = store.append("replay-step-1", first.account)
    restored = SQLiteStateStore(tmp_path / "simulation.sqlite3").latest()
    assert restored == saved


def test_simulation_is_independent_of_ambient_decimal_precision() -> None:
    from decimal import localcontext

    request = replay_request(
        normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
    )
    expected = simulate_bot_step(request, starting_balance=Decimal("100000"))
    with localcontext() as context:
        context.prec = 3
        assert simulate_bot_step(request, starting_balance=Decimal("100000")) == expected


def test_existing_portfolio_cannot_be_silently_discarded() -> None:
    from dataclasses import replace

    import pytest

    from susqali.domain.values import Price, Quantity
    from susqali.risk.portfolio import ContractSide, PortfolioPosition
    from susqali.simulation.bot import BotSimulationError

    request = replay_request(
        normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
    )
    position = PortfolioPosition(request.market, ContractSide.YES, Price(500000), Quantity(1))
    request = replace(
        request, portfolio_snapshot=replace(request.portfolio_snapshot, positions=(position,))
    )
    with pytest.raises(BotSimulationError, match="flat unencumbered"):
        simulate_bot_step(request, starting_balance=Decimal("100000"))


def test_rejected_decision_preserves_flat_account_without_orders() -> None:
    from dataclasses import replace

    request = replay_request(
        normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
    )
    result = simulate_bot_step(
        replace(request, mapping_approved=False), starting_balance=Decimal("100000")
    )
    assert result.account.balance == Decimal("100000")
    assert result.account.orders == ()
    assert result.account.positions == ()
    assert result.fill is None and result.order_state is None
    assert result.gross_scenario_pnl == ()


def test_explicit_fees_are_posted_and_cannot_exceed_reserved_allowance() -> None:
    import pytest

    from susqali.simulation.bot import BotSimulationError, ExecutionCostModel

    request = replay_request(
        normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
    )
    fees = ExecutionCostModel(Decimal("0.01"), Decimal("0.002"), Decimal("0.001"))
    result = simulate_bot_step(request, starting_balance=Decimal(100000), costs=fees)
    assert result.account.balance == Decimal("99994.970000")
    assert [value for _, value in result.net_scenario_pnl] == [Decimal("-5.04"), Decimal("4.96")]
    with pytest.raises(BotSimulationError, match="allowance"):
        simulate_bot_step(
            request,
            starting_balance=Decimal(100000),
            costs=ExecutionCostModel(Decimal(100), Decimal(0), Decimal(0)),
        )
    with pytest.raises(BotSimulationError, match="finite nonnegative"):
        ExecutionCostModel(Decimal("NaN"), Decimal(0), Decimal(0))
