from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest

from susqali.domain.values import Identifier, MarketKey, Office, Party, Price
from susqali.strategy.timing import (
    CancelReason,
    DecisionEvidence,
    DecisionHistory,
    ExecutionStyle,
    MakerTakerInputs,
    ResearchOrderIntent,
    RestingOrderCheck,
    TimingError,
    TimingPolicy,
    TimingReason,
    choose_execution_style,
    evaluate_timing,
    resting_order_cancel_reasons,
)

MARKET = MarketKey(
    datetime(2026, 11, 3, tzinfo=UTC).date(), Office.HOUSE, "AL", "02", Party.DEMOCRATIC
)
START = datetime(2026, 9, 30, 12, tzinfo=UTC)


def evidence(
    *,
    seconds: int = 0,
    name: str = "one",
    edge: str = "0.03",
    data_healthy: bool = True,
    **changes: Any,
) -> DecisionEvidence:
    values: dict[str, Any] = {
        "observation_id": Identifier(f"obs:{name}"),
        "strategy_id": Identifier("strategy:edge"),
        "market": MARKET,
        "evaluated_at": START + timedelta(seconds=seconds),
        "net_edge": Decimal(edge),
        "data_healthy": data_healthy,
        "mappings_verified": True,
        "valuation_stable": True,
        "portfolio_acceptable": True,
        "depth_acceptable": True,
        "no_conflicting_order": True,
        "execution_plan_ready": True,
    }
    values.update(changes)
    return DecisionEvidence(**values)


def policy(**changes: Any) -> TimingPolicy:
    values: dict[str, Any] = {
        "minimum_edge": Decimal("0.02"),
        "minimum_distinct_snapshots": 2,
        "minimum_persistence_seconds": 5,
        "debounce_seconds": 10,
    }
    values.update(changes)
    return TimingPolicy(**values)


def test_requires_prerequisites_persistence_and_unique_observations_before_intent() -> None:
    first = evaluate_timing(evidence(), DecisionHistory(), policy())
    assert first.reason is TimingReason.PERSISTENCE
    second = evaluate_timing(evidence(seconds=5, name="two"), first.history, policy())
    assert second.reason is TimingReason.READY
    assert second.intent is not None
    assert second.intent.submission_authorized is False
    assert second.intent.market == MARKET
    assert len(second.intent.intent_id.value) < 128


def test_each_missing_prerequisite_and_small_edge_blocks_and_resets_streak() -> None:
    for field in (
        "data_healthy",
        "mappings_verified",
        "valuation_stable",
        "portfolio_acceptable",
        "depth_acceptable",
        "no_conflicting_order",
        "execution_plan_ready",
    ):
        result = evaluate_timing(
            replace(evidence(), **cast(Any, {field: False})), DecisionHistory(), policy()
        )
        assert result.reason is TimingReason.PREREQUISITE_MISSING
        assert result.history.evidence == ()
    too_small = evaluate_timing(evidence(edge="0.01"), DecisionHistory(), policy())
    assert too_small.reason is TimingReason.EDGE_TOO_SMALL
    assert too_small.history.evidence == ()


def test_duplicate_out_of_order_and_debounce_are_rejected_without_intent() -> None:
    one = evidence()
    first = evaluate_timing(one, DecisionHistory(), policy())
    duplicate = evaluate_timing(one, first.history, policy())
    assert duplicate.reason is TimingReason.DUPLICATE
    assert duplicate.intent is None
    out_of_order = evaluate_timing(evidence(seconds=-1, name="old"), first.history, policy())
    assert out_of_order.reason is TimingReason.OUT_OF_ORDER
    two = evaluate_timing(evidence(seconds=5, name="two"), first.history, policy())
    three = evaluate_timing(evidence(seconds=6, name="three"), two.history, policy())
    assert three.reason is TimingReason.DEBOUNCE
    assert three.intent is None


def test_streak_is_scoped_to_market_and_strategy_and_duration_floor() -> None:
    first = evaluate_timing(evidence(), DecisionHistory(), policy(minimum_persistence_seconds=0))
    different_strategy = replace(
        evidence(seconds=5, name="two"), strategy_id=Identifier("strategy:other")
    )
    isolated = evaluate_timing(
        different_strategy, first.history, policy(minimum_persistence_seconds=0)
    )
    assert isolated.reason is TimingReason.PERSISTENCE
    short = evaluate_timing(evidence(seconds=2, name="short"), first.history, policy())
    assert short.reason is TimingReason.PERSISTENCE


def test_maker_taker_policy_accounts_for_depth_edge_and_fair_value_stability() -> None:
    taker = MakerTakerInputs(
        Decimal("0.03"), Decimal("0.04"), Decimal("0.02"), Decimal(10), Decimal(10), True
    )
    assert choose_execution_style(taker) is ExecutionStyle.TAKER
    thin = replace(taker, visible_depth=Decimal(1))
    assert choose_execution_style(thin) is ExecutionStyle.MAKER
    unstable = replace(thin, fair_value_stable=False)
    assert choose_execution_style(unstable) is ExecutionStyle.WAIT
    weak = replace(
        taker, executable_net_edge_after_depth=Decimal("0.01"), resting_net_edge=Decimal("0.01")
    )
    assert choose_execution_style(weak) is ExecutionStyle.WAIT


def test_resting_order_cancel_advice_reports_all_reasons_without_side_effects() -> None:
    check = RestingOrderCheck(
        "buy",
        Price.from_string("0.50"),
        Price.from_string("0.48"),
        60,
        60,
        False,
        False,
        False,
        True,
    )
    reasons = resting_order_cancel_reasons(check)
    assert reasons == (
        CancelReason.FAIR_VALUE_THROUGH_ORDER,
        CancelReason.STALE,
        CancelReason.STRATEGY_WITHDREW,
        CancelReason.RISK_CHANGED,
        CancelReason.FEED_DEGRADED,
        CancelReason.PHASE_CUTOFF,
    )
    assert resting_order_cancel_reasons(replace(check, side="sell")) == (
        CancelReason.STALE,
        CancelReason.STRATEGY_WITHDREW,
        CancelReason.RISK_CHANGED,
        CancelReason.FEED_DEGRADED,
        CancelReason.PHASE_CUTOFF,
    )


def test_timing_and_cancel_records_reject_invalid_inputs() -> None:
    with pytest.raises(TimingError, match="bounded Decimal"):
        replace(evidence(), net_edge=Decimal("NaN"))
    with pytest.raises(TimingError, match="explicit boolean"):
        replace(evidence(), depth_acceptable=1)  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="At least one"):
        policy(minimum_distinct_snapshots=0)
    with pytest.raises(TimingError, match="Minimum edge"):
        policy(minimum_edge=Decimal("NaN"))
    with pytest.raises(TimingError, match="nonnegative integers"):
        policy(debounce_seconds=True)
    with pytest.raises(TimingError, match="never submission-authorized"):
        ResearchOrderIntent(
            Identifier("intent:x"), Identifier("strategy:x"), MARKET, START, Decimal(1), True
        )
    with pytest.raises(TimingError, match="side must"):
        resting_order_cancel_reasons(
            RestingOrderCheck("bad", Price(1), Price(2), 0, 1, True, True, True, False)
        )


def test_timing_input_validation_branches_fail_closed() -> None:
    with pytest.raises(TimingError, match="identifiers"):
        replace(evidence(), observation_id="bad")  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="canonical"):
        replace(evidence(), market="bad")  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="immutable tuple"):
        DecisionHistory([evidence()])  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="typed evidence"):
        DecisionHistory(("bad",))  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="Expected typed decision"):
        evaluate_timing(None, DecisionHistory(), policy())  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="Expected typed timing"):
        evaluate_timing(evidence(), DecisionHistory(), None)  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="Maker/taker amounts"):
        replace(
            MakerTakerInputs(Decimal(1), Decimal(1), Decimal(1), Decimal(1), Decimal(1), True),
            visible_depth=Decimal("NaN"),
        )
    with pytest.raises(TimingError, match="explicit"):
        replace(
            MakerTakerInputs(Decimal(1), Decimal(1), Decimal(1), Decimal(1), Decimal(1), True),
            fair_value_stable=1,  # type: ignore[arg-type]
        )
    with pytest.raises(TimingError, match="Expected typed maker/taker"):
        choose_execution_style(None)  # type: ignore[arg-type]


def test_intent_and_resting_order_value_object_validation() -> None:
    valid = ResearchOrderIntent(
        Identifier("intent:test"), Identifier("strategy:test"), MARKET, START, Decimal("0.1")
    )
    with pytest.raises(TimingError, match="identifiers"):
        replace(valid, intent_id="bad")  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="canonical"):
        replace(valid, market="bad")  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="bounded"):
        replace(valid, expected_net_edge=Decimal(-1))
    base = RestingOrderCheck("buy", Price(10), Price(20), 0, 1, True, True, True, False)
    with pytest.raises(TimingError, match="canonical"):
        replace(base, limit_price="bad")  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="integer seconds"):
        replace(base, age_seconds=True)
    with pytest.raises(TimingError, match="explicit booleans"):
        replace(base, feed_healthy=1)  # type: ignore[arg-type]
    with pytest.raises(TimingError, match="integer seconds"):
        replace(base, maximum_age_seconds=1.5)  # type: ignore[arg-type]


def test_cancel_boundaries_and_clear_resting_order() -> None:
    clear = RestingOrderCheck("buy", Price(10), Price(20), 0, 60, True, True, True, False)
    assert resting_order_cancel_reasons(clear) == ()
    sell_through = replace(clear, side="sell", fair_value=Price(20))
    assert resting_order_cancel_reasons(sell_through) == (CancelReason.FAIR_VALUE_THROUGH_ORDER,)
    with pytest.raises(TimingError, match="cannot be negative"):
        replace(clear, maximum_age_seconds=-1)
    with pytest.raises(TimingError, match="cannot be negative"):
        resting_order_cancel_reasons(
            RestingOrderCheck("buy", Price(1), Price(2), -1, 1, True, True, True, False)
        )


@pytest.mark.parametrize("count", [1, 2, 3])
def test_frequent_updates_preserve_persistence_start(count: int) -> None:
    history = DecisionHistory()
    for second in range(6):
        result = evaluate_timing(
            evidence(seconds=second, name=str(second)),
            history,
            policy(minimum_distinct_snapshots=count),
        )
        history = result.history
        assert len(history.evidence) <= count
        assert result.reason is (TimingReason.READY if second == 5 else TimingReason.PERSISTENCE)


def test_reset_retains_time_watermark_and_starts_a_new_streak() -> None:
    first = evaluate_timing(evidence(), DecisionHistory(), policy())
    failed = evaluate_timing(
        evidence(seconds=10, name="failed", data_healthy=False), first.history, policy()
    )
    assert failed.history.evidence == ()
    old = evaluate_timing(evidence(seconds=5, name="old"), failed.history, policy())
    assert old.reason is TimingReason.OUT_OF_ORDER
    duplicate = evaluate_timing(
        evidence(seconds=10, name="failed", data_healthy=False), failed.history, policy()
    )
    assert duplicate.reason is TimingReason.DUPLICATE
    resumed = evaluate_timing(evidence(seconds=11, name="resume"), failed.history, policy())
    assert resumed.reason is TimingReason.PERSISTENCE
    assert resumed.history.persistence_started_at == START + timedelta(seconds=11)


def test_zero_equal_or_negative_edge_never_generates_an_intent() -> None:
    for edge in ("-0.01", "0", "0.02"):
        result = evaluate_timing(
            evidence(edge=edge),
            DecisionHistory(),
            policy(minimum_distinct_snapshots=1, minimum_persistence_seconds=0),
        )
        assert result.reason is TimingReason.EDGE_TOO_SMALL
    inputs = MakerTakerInputs(Decimal(-1), Decimal(0), Decimal(0), Decimal(10), Decimal(1), True)
    assert choose_execution_style(inputs) is ExecutionStyle.WAIT
    with pytest.raises(TimingError, match="positive"):
        replace(inputs, proposed_size=Decimal(0))


def test_intent_identity_includes_strategy_and_market() -> None:
    instant = policy(minimum_distinct_snapshots=1, minimum_persistence_seconds=0)
    first = evaluate_timing(evidence(), DecisionHistory(), instant)
    other = evaluate_timing(
        evidence(strategy_id=Identifier("strategy:other")), DecisionHistory(), instant
    )
    assert first.intent is not None and other.intent is not None
    assert first.intent.intent_id != other.intent.intent_id
    switched = evaluate_timing(
        evidence(strategy_id=Identifier("strategy:other")), first.history, instant
    )
    assert switched.reason is TimingReason.READY


def test_history_rejects_duplicates_disorder_and_mixed_streams() -> None:
    first, second = evidence(), evidence(seconds=1, name="second")
    with pytest.raises(TimingError, match="unique"):
        DecisionHistory((first, first))
    with pytest.raises(TimingError, match="chronological"):
        DecisionHistory((second, first))
    with pytest.raises(TimingError, match="one market"):
        DecisionHistory((first, replace(second, strategy_id=Identifier("other"))))
    with pytest.raises(TimingError, match="precede"):
        DecisionHistory((first,), persistence_started_at=second.evaluated_at)
    with pytest.raises(TimingError, match="typed evidence"):
        DecisionHistory(last_observation=cast(Any, "bad"))
    with pytest.raises(TimingError, match="latest retained"):
        DecisionHistory((first,), last_observation=second)
    with pytest.raises(TimingError, match="typed resting"):
        resting_order_cancel_reasons(cast(Any, None))


def test_restored_history_only_counts_consecutive_qualifying_suffix() -> None:
    history = DecisionHistory(
        (evidence(), evidence(seconds=1, name="bad", edge="-0.1"), evidence(seconds=2, name="good"))
    )
    result = evaluate_timing(evidence(seconds=5, name="next"), history, policy())
    assert result.reason is TimingReason.PERSISTENCE
    assert result.history.persistence_started_at == START + timedelta(seconds=2)
    with pytest.raises(TimingError, match="edges must be bounded"):
        MakerTakerInputs(Decimal("NaN"), Decimal(1), Decimal(0), Decimal(1), Decimal(1), True)
