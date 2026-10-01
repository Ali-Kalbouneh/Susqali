import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from susqali.domain.events import MarketDataQuote
from susqali.domain.values import Identifier, Quantity, Venue
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore, StoredSnapshot
from susqali.finance.decision import FinancialDecisionRequest
from susqali.simulation.bot import BotSimulationError, ExecutionCostModel
from susqali.simulation.fills import FillResult, QueueModel, SimulatedOrder, simulate_fill
from susqali.simulation.recorded import RecordedEvent, load_bot_recording
from susqali.simulation.runner import persist_bot_replay, run_bot_recording
from tests.integration.test_financial_pipeline import (
    normalized_three_venue_snapshot,
    replay_request,
)


def policy() -> FinancialDecisionRequest:
    return replay_request(
        normalized_three_venue_snapshot((Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ))
    )


COSTS = ExecutionCostModel(Decimal("0.01"), Decimal("0.002"), Decimal("0.001"))


def test_recorded_holdings_risk_recovery_and_net_settlement(
    repo_root: Path, tmp_path: Path
) -> None:
    events, source_hash = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    result = run_bot_recording(events, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
    assert len(source_hash) == 64
    assert result.duplicates == 1
    assert result.cash == Decimal("100009.920000")
    assert result.final_net_pnl == Decimal("9.920000")
    assert [
        decision.fill.filled_quantity.units for decision in result.decisions if decision.fill
    ] == [10, 10]
    assert result.decisions[2].reason == "held_position_quote_unusable"
    assert result.decisions[3].disposition == "reject"
    assert result.decisions[-1].reason == "market_settled"
    assert result.snapshots[4][1].positions[0].quantity == Decimal(10)
    assert result.snapshots[-1][1].positions == ()
    assert result.orders_submitted == 0
    assert len(result.digest()) == 64
    baseline = json.loads((repo_root / "tests/baselines/bot-recording-v1.json").read_text())
    assert source_hash == baseline["source_sha256"]
    assert result.config_hash == baseline["config_hash"]
    assert result.recording_hash == baseline["recording_hash"]
    assert result.digest() == baseline["result_digest"]
    assert str(result.maximum_drawdown) == baseline["maximum_drawdown"]
    with localcontext() as context:
        context.prec = 3
        assert (
            run_bot_recording(events, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
            == result
        )
    store = SQLiteStateStore(tmp_path / "state.sqlite3")
    prefix = run_bot_recording(
        events[:6], (policy(),), starting_balance=Decimal(100000), costs=COSTS
    )
    persist_bot_replay(prefix, store)
    assert prefix.final_net_pnl is None
    persist_bot_replay(result, SQLiteStateStore(tmp_path / "state.sqlite3"))
    persist_bot_replay(result, store)
    recovered = store.latest()
    assert recovered is not None and recovered.snapshot == result.snapshots[-1][1]


def test_no_settlement_recycles_balance_and_losing_settlement_posts_fees(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    open_result = run_bot_recording(
        events[:6], (policy(),), starting_balance=Decimal(100000), costs=COSTS
    )
    assert open_result.cash == Decimal("99994.970000")
    assert open_result.final_net_pnl is None
    lose = (*events[:-2], replace(events[-2], outcome_yes=False), events[-1])
    lost = run_bot_recording(lose, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
    assert lost.final_net_pnl == Decimal("-10.080000")


def test_replay_rejects_conflicting_event_clock_and_settlement(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    with pytest.raises(BotSimulationError, match="duplicate"):
        run_bot_recording(
            (events[0], replace(events[0], at=events[0].at + timedelta(seconds=1))),
            (policy(),),
            starting_balance=Decimal(100000),
            costs=COSTS,
        )
    with pytest.raises(BotSimulationError, match="times"):
        run_bot_recording(
            (events[1], events[0]), (policy(),), starting_balance=Decimal(100000), costs=COSTS
        )
    conflicting = replace(
        events[-2],
        event_id=Identifier("settle:conflict"),
        at=events[-1].at + timedelta(seconds=1),
        outcome_yes=False,
    )
    with pytest.raises(BotSimulationError, match="Settlement"):
        run_bot_recording(
            (*events, conflicting), (policy(),), starting_balance=Decimal(100000), costs=COSTS
        )


def test_fee_model_cannot_bypass_reserved_risk_allowance(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    excessive = ExecutionCostModel(Decimal(10), Decimal(0), Decimal(0))
    with pytest.raises(BotSimulationError, match="allowance"):
        run_bot_recording(events, (policy(),), starting_balance=Decimal(100000), costs=excessive)
    assert COSTS.entry_cost(Quantity(0)) == 0


@pytest.mark.parametrize(
    "payload", ["", "{}", "[]", '{"kind":"evaluate","kind":"settlement"}', "\n"]
)
def test_malformed_recordings_fail_wholly(tmp_path: Path, payload: str) -> None:
    # The fixture writer is test-only; no production artifact is rewritten.
    path = tmp_path / "recording.jsonl"
    path.write_text(payload)
    with pytest.raises(BotSimulationError):
        load_bot_recording(path)


def test_typed_record_rejects_missing_quote_or_outcome() -> None:
    template = policy()
    with pytest.raises(BotSimulationError, match="quote"):
        RecordedEvent(Identifier("bad:quote"), template.evaluated_at, "snapshot", template.market)
    with pytest.raises(BotSimulationError, match="outcome"):
        RecordedEvent(
            Identifier("bad:outcome"), template.evaluated_at, "settlement", template.market
        )


@pytest.mark.parametrize("available", [0, 3])
def test_execution_depth_loss_cancels_remainder_and_posts_only_actual_fees(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, available: int
) -> None:
    # Fault injection: liquidity disappears between risk evaluation and execution.
    def changed_depth(
        order: SimulatedOrder,
        quote: MarketDataQuote,
        *,
        queue_model: QueueModel,
        now: datetime,
        maximum_age_ms: int,
    ) -> FillResult:
        return simulate_fill(
            order,
            replace(quote, ask_size=Decimal(available)),
            queue_model=queue_model,
            now=now,
            maximum_age_ms=maximum_age_ms,
        )

    monkeypatch.setattr("susqali.simulation.runner.simulate_fill", changed_depth)
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    result = run_bot_recording(
        events[:4], (policy(),), starting_balance=Decimal(100000), costs=COSTS
    )
    account = result.snapshots[-1][1]
    assert account.orders[0].status is OrderStatus.CANCELLED
    assert account.orders[0].filled_quantity.units == available
    assert account.balance == Decimal(100000) - Decimal("0.5") * available - COSTS.entry_cost(
        Quantity(available)
    )
    assert sum((position.quantity for position in account.positions), Decimal(0)) == available


def test_replay_recovery_in_new_process_and_bounded_snapshot_id(
    repo_root: Path, tmp_path: Path
) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    prefix = run_bot_recording(
        events[:6], (policy(),), starting_balance=Decimal(100000), costs=COSTS
    )
    database = tmp_path / "restart.sqlite3"
    persist_bot_replay(prefix, SQLiteStateStore(database))
    script = """
from pathlib import Path
from decimal import Decimal
import sys
from tests.replay.test_bot_recording import policy, COSTS
from susqali.simulation.recorded import load_bot_recording
from susqali.simulation.runner import run_bot_recording, persist_bot_replay
from susqali.execution.state_store import SQLiteStateStore
events, _ = load_bot_recording(Path('tests/fixtures/replay/bot-v1.jsonl'))
result = run_bot_recording(events, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
persist_bot_replay(result, SQLiteStateStore(Path(sys.argv[1])))
print(result.digest())
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(database)],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    complete = run_bot_recording(events, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
    assert process.stdout.strip() == complete.digest()
    restored = SQLiteStateStore(database).latest()
    assert restored is not None and restored.snapshot == complete.snapshots[-1][1]
    long_event = replace(events[3], event_id=Identifier("x" * 128))
    long_result = run_bot_recording(
        (long_event,), (policy(),), starting_balance=Decimal(100000), costs=COSTS
    )
    persist_bot_replay(long_result, SQLiteStateStore(tmp_path / "long.sqlite3"))


def test_consumed_depth_and_carried_exposure_prevent_repeated_overbuy(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    quote = events[2].quote
    assert quote is not None
    thin = (
        *events[:2],
        replace(events[2], quote=replace(quote, ask_size=Decimal(10))),
        *events[3:6],
    )
    result = run_bot_recording(thin, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
    assert result.snapshots[-1][1].positions[0].quantity == 10
    assert result.decisions[-1].disposition != "propose"
    capped = replace(
        policy(), risk_limits=replace(policy().risk_limits, maximum_contract_notional=Decimal(6))
    )
    limited = run_bot_recording(
        events[:6], (capped,), starting_balance=Decimal(100000), costs=COSTS
    )
    assert limited.snapshots[-1][1].positions[0].quantity == 10
    assert limited.decisions[-1].disposition == "reject"


def test_interrupted_snapshot_batch_recovers_from_committed_prefix(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    result = run_bot_recording(events, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
    path = tmp_path / "interrupted.sqlite3"
    store = SQLiteStateStore(path)
    original = SQLiteStateStore.append
    count = 0

    def interrupted(
        self: SQLiteStateStore, source_id: str, snapshot: AccountSnapshot
    ) -> StoredSnapshot:
        nonlocal count
        count += 1
        if count == 6:
            raise OSError("injected interruption")
        return original(self, source_id, snapshot)

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteStateStore, "append", interrupted)
        with pytest.raises(OSError, match="interruption"):
            persist_bot_replay(result, store)
    persist_bot_replay(result, SQLiteStateStore(path))
    restored = store.latest()
    assert restored is not None and restored.snapshot == result.snapshots[-1][1]


def test_kill_switch_is_part_of_replay_configuration(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    template = policy()
    stopped = replace(
        template, portfolio_snapshot=replace(template.portfolio_snapshot, kill_switch_active=True)
    )
    running = run_bot_recording(events, (template,), starting_balance=Decimal(100000), costs=COSTS)
    halted = run_bot_recording(events, (stopped,), starting_balance=Decimal(100000), costs=COSTS)
    assert running.config_hash != halted.config_hash
    assert halted.snapshots[-1][1].orders == ()


def test_feed_outage_breaks_persistence_before_recovery(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    template = policy()
    template = replace(
        template, timing_policy=replace(template.timing_policy, minimum_distinct_snapshots=2)
    )
    old_quote = events[2].quote
    assert old_quote is not None
    fresh_id = Identifier("s:distinct")
    fresh_at = events[3].at + timedelta(milliseconds=50)
    fresh = replace(
        events[2],
        event_id=fresh_id,
        at=fresh_at,
        quote=replace(
            old_quote,
            event_id=fresh_id,
            received_timestamp=fresh_at,
            event_timestamp=fresh_at,
            sequence=2,
        ),
    )
    result = run_bot_recording(
        (*events[:4], fresh, *events[5:]),
        (template,),
        starting_balance=Decimal(100000),
        costs=COSTS,
    )
    assert result.decisions[0].disposition == "wait"
    assert result.decisions[1].fill is not None
    recovered = next(
        item for item in result.decisions if item.event_id == Identifier("eval:recovered")
    )
    assert recovered.disposition == "wait"
    assert recovered.fill is None


@pytest.mark.parametrize("value", [Decimal("1e1000"), Decimal("1e-1000")])
def test_fee_model_rejects_unbounded_decimal_amounts(value: Decimal) -> None:
    with pytest.raises(BotSimulationError):
        ExecutionCostModel(value, Decimal(0), Decimal(0))


def test_repeated_evaluation_is_not_a_distinct_market_snapshot(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    template = policy()
    template = replace(
        template, timing_policy=replace(template.timing_policy, minimum_distinct_snapshots=2)
    )
    result = run_bot_recording(
        events[:6], (template,), starting_balance=Decimal(100000), costs=COSTS
    )
    assert result.snapshots[-1][1].orders == ()
    assert all(item.fill is None for item in result.decisions)


def test_outage_does_not_waive_debounce(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    template = policy()
    template = replace(template, timing_policy=replace(template.timing_policy, debounce_seconds=10))
    result = run_bot_recording(events, (template,), starting_balance=Decimal(100000), costs=COSTS)
    assert len(result.snapshots[-1][1].orders) == 1
    recovered = next(
        item for item in result.decisions if item.event_id == Identifier("eval:recovered")
    )
    assert recovered.fill is None


def test_stale_flat_account_evaluation_breaks_signal_streak(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    template = policy()
    template = replace(
        template, timing_policy=replace(template.timing_policy, minimum_distinct_snapshots=2)
    )
    stale = replace(
        events[5], event_id=Identifier("eval:stale"), at=events[5].at + timedelta(seconds=10)
    )
    recovered_events = []
    for index, event in enumerate(events[:3]):
        assert event.quote is not None
        at = stale.at + timedelta(seconds=index + 1)
        event_id = Identifier(f"fresh:{index}")
        recovered_events.append(
            replace(
                event,
                at=at,
                event_id=event_id,
                quote=replace(
                    event.quote, event_id=event_id, received_timestamp=at, event_timestamp=at
                ),
            )
        )
    recovered = replace(
        events[3], event_id=Identifier("eval:fresh"), at=stale.at + timedelta(seconds=4)
    )
    result = run_bot_recording(
        (*events[:4], stale, *recovered_events, recovered),
        (template,),
        starting_balance=Decimal(100000),
        costs=COSTS,
    )
    assert result.snapshots[-1][1].orders == ()
    assert result.decisions[-1].disposition == "wait"


def test_no_side_settlement_uses_complement_price_and_correct_outcome(repo_root: Path) -> None:
    from susqali.domain.values import Price
    from susqali.risk.portfolio import ContractSide

    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    inverted = tuple(
        replace(event, quote=replace(event.quote, best_bid=Price(290000), best_ask=Price(310000)))
        if event.quote is not None and event.quote.venue is not Venue.SUSQ
        else event
        for event in events
    )
    loses = run_bot_recording(inverted, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
    assert loses.final_net_pnl == Decimal("-12.08")
    assert loses.snapshots[3][1].positions[0].side is ContractSide.NO
    no_wins = (*inverted[:-2], replace(inverted[-2], outcome_yes=False), inverted[-1])
    wins = run_bot_recording(no_wins, (policy(),), starting_balance=Decimal(100000), costs=COSTS)
    assert wins.final_net_pnl == Decimal("7.92")


@pytest.mark.parametrize("no_side", [False, True])
@pytest.mark.parametrize("depth,expected_quantity", [(9, 10), (15, 20)])
def test_aggregate_liquidation_depth_blocks_unvalued_new_exposure(
    repo_root: Path, no_side: bool, depth: int, expected_quantity: int
) -> None:
    from susqali.domain.values import Price

    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    initial = tuple(
        replace(event, quote=replace(event.quote, best_bid=Price(290000), best_ask=Price(310000)))
        if no_side and event.quote is not None and event.quote.venue is not Venue.SUSQ
        else event
        for event in events[:4]
    )
    quote = initial[2].quote
    assert quote is not None
    at = initial[-1].at + timedelta(milliseconds=100)
    identity = Identifier("s:thin")
    thin_quote = replace(
        quote,
        event_id=identity,
        received_timestamp=at,
        event_timestamp=at,
        ask_size=Decimal(depth) if no_side else quote.ask_size,
        bid_size=quote.bid_size if no_side else Decimal(depth),
    )
    thin = RecordedEvent(identity, at, "snapshot", quote.market, thin_quote)
    first = replace(
        initial[-1], event_id=Identifier("eval:thin1"), at=at + timedelta(milliseconds=100)
    )
    second = replace(first, event_id=Identifier("eval:thin2"), at=at + timedelta(milliseconds=200))
    result = run_bot_recording(
        (*initial, thin, first, second), (policy(),), starting_balance=Decimal(100000), costs=COSTS
    )
    assert result.snapshots[-1][1].positions[0].quantity == expected_quantity
    assert result.decisions[-1].reason == "held_position_quote_unusable"
    assert result.unavailable_equity_marks > 0
    assert result.final_net_pnl is None
