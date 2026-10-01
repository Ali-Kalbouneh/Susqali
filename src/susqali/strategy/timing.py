"""Persistence, debouncing, non-submitting intents, and stale-order advice."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256

from susqali.domain.values import Identifier, MarketKey, Price, utc
from susqali.risk.engine import _amount


class TimingError(ValueError):
    """Invalid evidence, policy, or evaluation history."""


@dataclass(frozen=True, slots=True)
class DecisionEvidence:
    observation_id: Identifier
    strategy_id: Identifier
    market: MarketKey
    evaluated_at: datetime
    net_edge: Decimal
    data_healthy: bool
    mappings_verified: bool
    valuation_stable: bool
    portfolio_acceptable: bool
    depth_acceptable: bool
    no_conflicting_order: bool
    execution_plan_ready: bool
    signal_key: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.observation_id, Identifier) or not isinstance(
            self.strategy_id, Identifier
        ):
            raise TimingError("Decision evidence identifiers must be validated")
        if not isinstance(self.signal_key, str):
            raise TimingError("Signal key must be text")
        if not isinstance(self.market, MarketKey):
            raise TimingError("Decision market must be canonical")
        object.__setattr__(self, "evaluated_at", utc(self.evaluated_at))
        if not isinstance(self.net_edge, Decimal) or not _amount(self.net_edge.copy_abs()):
            raise TimingError("Net edge must be a bounded Decimal")
        if any(
            type(value) is not bool
            for value in (
                self.data_healthy,
                self.mappings_verified,
                self.valuation_stable,
                self.portfolio_acceptable,
                self.depth_acceptable,
                self.no_conflicting_order,
                self.execution_plan_ready,
            )
        ):
            raise TimingError("Every decision prerequisite must be an explicit boolean")

    @property
    def prerequisites_met(self) -> bool:
        return all(
            (
                self.data_healthy,
                self.mappings_verified,
                self.valuation_stable,
                self.portfolio_acceptable,
                self.depth_acceptable,
                self.no_conflicting_order,
                self.execution_plan_ready,
            )
        )


@dataclass(frozen=True, slots=True)
class TimingPolicy:
    minimum_edge: Decimal
    minimum_distinct_snapshots: int
    minimum_persistence_seconds: int
    debounce_seconds: int

    def __post_init__(self) -> None:
        if not _amount(self.minimum_edge):
            raise TimingError("Minimum edge must be a bounded nonnegative Decimal")
        for value in (
            self.minimum_distinct_snapshots,
            self.minimum_persistence_seconds,
            self.debounce_seconds,
        ):
            if type(value) is not int or value < 0:
                raise TimingError("Timing policy counts must be nonnegative integers")
        if self.minimum_distinct_snapshots < 1:
            raise TimingError("At least one distinct snapshot is required")


@dataclass(frozen=True, slots=True)
class DecisionHistory:
    evidence: tuple[DecisionEvidence, ...] = ()
    last_intent_at: datetime | None = None
    # Keep time continuity independently of the bounded snapshot window.
    persistence_started_at: datetime | None = None
    last_observation: DecisionEvidence | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.evidence, tuple):
            raise TimingError("Decision history must be an immutable tuple")
        if any(not isinstance(item, DecisionEvidence) for item in self.evidence):
            raise TimingError("Decision history must contain typed evidence")
        if self.last_intent_at is not None:
            object.__setattr__(self, "last_intent_at", utc(self.last_intent_at))
        if self.persistence_started_at is not None:
            object.__setattr__(self, "persistence_started_at", utc(self.persistence_started_at))
        if self.last_observation is not None and not isinstance(
            self.last_observation, DecisionEvidence
        ):
            raise TimingError("Last observation must be typed evidence")
        if len({item.observation_id for item in self.evidence}) != len(self.evidence):
            raise TimingError("History observation identifiers must be unique")
        if any(
            a.evaluated_at >= b.evaluated_at
            for a, b in zip(self.evidence, self.evidence[1:], strict=False)
        ):
            raise TimingError("History evidence must be strictly chronological")
        if self.evidence and any(
            (item.strategy_id, item.market, item.signal_key)
            != (self.evidence[0].strategy_id, self.evidence[0].market, self.evidence[0].signal_key)
            for item in self.evidence
        ):
            raise TimingError("History must describe one market and strategy")
        if self.persistence_started_at is not None and (
            not self.evidence or self.persistence_started_at > self.evidence[0].evaluated_at
        ):
            raise TimingError("Persistence start must precede qualifying evidence")
        if (
            self.last_observation is not None
            and self.evidence
            and self.last_observation != self.evidence[-1]
        ):
            raise TimingError("Last observation must match the latest retained evidence")


class TimingReason(StrEnum):
    READY = "ready"
    PREREQUISITE_MISSING = "prerequisite_missing"
    EDGE_TOO_SMALL = "edge_too_small"
    PERSISTENCE = "persistence_not_met"
    DEBOUNCE = "debounce_active"
    DUPLICATE = "duplicate_observation"
    OUT_OF_ORDER = "out_of_order_observation"


@dataclass(frozen=True, slots=True)
class ResearchOrderIntent:
    """A proposal record for review/replay only; it cannot be submitted."""

    intent_id: Identifier
    strategy_id: Identifier
    market: MarketKey
    created_at: datetime
    expected_net_edge: Decimal
    submission_authorized: bool = False

    def __post_init__(self) -> None:
        if not all(isinstance(i, Identifier) for i in (self.intent_id, self.strategy_id)):
            raise TimingError("Intent identifiers must be validated")
        if not isinstance(self.market, MarketKey):
            raise TimingError("Intent market must be canonical")
        object.__setattr__(self, "created_at", utc(self.created_at))
        if not _amount(self.expected_net_edge):
            raise TimingError("Intent edge must be a bounded nonnegative Decimal")
        if self.submission_authorized is not False:
            raise TimingError("Research intents are never submission-authorized")


@dataclass(frozen=True, slots=True)
class TimingDecision:
    reason: TimingReason
    history: DecisionHistory
    intent: ResearchOrderIntent | None


def evaluate_timing(
    evidence: DecisionEvidence,
    history: DecisionHistory,
    policy: TimingPolicy,
) -> TimingDecision:
    """Pure gate: snapshots can qualify, but venue calls are not represented."""
    if not isinstance(evidence, DecisionEvidence) or not isinstance(history, DecisionHistory):
        raise TimingError("Expected typed decision evidence and history")
    if not isinstance(policy, TimingPolicy):
        raise TimingError("Expected typed timing policy")
    latest = history.last_observation or (history.evidence[-1] if history.evidence else None)
    same_stream = latest is None or (
        latest.strategy_id == evidence.strategy_id and latest.market == evidence.market
    )
    if not same_stream:
        # The caller may switch streams, but may not share persistence or debounce.
        history = DecisionHistory()
        latest = None
    elif latest is not None and latest.signal_key != evidence.signal_key:
        # A changed side/style/size starts a new streak, not a fresh debounce clock.
        history = DecisionHistory(last_intent_at=history.last_intent_at, last_observation=latest)
    if (latest is not None and latest.observation_id == evidence.observation_id) or any(
        item.observation_id == evidence.observation_id for item in history.evidence
    ):
        return TimingDecision(TimingReason.DUPLICATE, history, None)
    if latest is not None and evidence.evaluated_at <= latest.evaluated_at:
        return TimingDecision(TimingReason.OUT_OF_ORDER, history, None)
    qualifies = evidence.prerequisites_met and evidence.net_edge > policy.minimum_edge
    # Only a consecutive qualifying suffix counts if a caller restores history.
    qualifying: list[DecisionEvidence] = []
    for item in history.evidence:
        if item.prerequisites_met and item.net_edge > policy.minimum_edge:
            qualifying.append(item)
        else:
            qualifying.clear()
    started = (
        history.persistence_started_at
        if qualifying and len(qualifying) == len(history.evidence)
        else None
    )
    if qualifies:
        started = started or (qualifying[0].evaluated_at if qualifying else evidence.evaluated_at)
    else:
        started = None
    updated_history = DecisionHistory(
        evidence=(*qualifying, evidence)[-policy.minimum_distinct_snapshots :] if qualifies else (),
        last_intent_at=history.last_intent_at,
        persistence_started_at=started,
        last_observation=evidence,
    )
    if not evidence.prerequisites_met:
        return TimingDecision(TimingReason.PREREQUISITE_MISSING, updated_history, None)
    if not qualifies:
        return TimingDecision(TimingReason.EDGE_TOO_SMALL, updated_history, None)
    assert started is not None
    if len(
        updated_history.evidence
    ) < policy.minimum_distinct_snapshots or evidence.evaluated_at - started < timedelta(
        seconds=policy.minimum_persistence_seconds
    ):
        return TimingDecision(TimingReason.PERSISTENCE, updated_history, None)
    if (
        history.last_intent_at is not None
        and evidence.evaluated_at - history.last_intent_at
        < timedelta(seconds=policy.debounce_seconds)
    ):
        return TimingDecision(TimingReason.DEBOUNCE, updated_history, None)
    identity = (
        evidence.observation_id.value,
        evidence.strategy_id.value,
        evidence.market.stable_key(),
        evidence.signal_key,
        evidence.evaluated_at.isoformat(),
        str(evidence.net_edge),
    )
    intent = ResearchOrderIntent(
        intent_id=Identifier(f"intent:{sha256(json.dumps(identity).encode()).hexdigest()}"),
        strategy_id=evidence.strategy_id,
        market=evidence.market,
        created_at=evidence.evaluated_at,
        expected_net_edge=evidence.net_edge,
    )
    return TimingDecision(
        TimingReason.READY,
        replace(updated_history, last_intent_at=evidence.evaluated_at),
        intent,
    )


class CancelReason(StrEnum):
    FAIR_VALUE_THROUGH_ORDER = "fair_value_through_order"
    STALE = "stale"
    STRATEGY_WITHDREW = "strategy_withdrew"
    RISK_CHANGED = "risk_changed"
    FEED_DEGRADED = "feed_degraded"
    PHASE_CUTOFF = "phase_cutoff"


@dataclass(frozen=True, slots=True)
class RestingOrderCheck:
    side: str
    limit_price: Price
    fair_value: Price
    age_seconds: int
    maximum_age_seconds: int
    strategy_wants_exposure: bool
    risk_still_acceptable: bool
    feed_healthy: bool
    phase_cutoff_reached: bool

    def __post_init__(self) -> None:
        if self.side not in ("buy", "sell"):
            raise TimingError("Resting order side must be buy or sell")
        if not isinstance(self.limit_price, Price) or not isinstance(self.fair_value, Price):
            raise TimingError("Resting-order prices must be canonical")
        if type(self.age_seconds) is not int or type(self.maximum_age_seconds) is not int:
            raise TimingError("Order age values must be integer seconds")
        if self.age_seconds < 0 or self.maximum_age_seconds < 0:
            raise TimingError("Order age values cannot be negative")
        if any(
            type(value) is not bool
            for value in (
                self.strategy_wants_exposure,
                self.risk_still_acceptable,
                self.feed_healthy,
                self.phase_cutoff_reached,
            )
        ):
            raise TimingError("Resting-order status flags must be explicit booleans")


def resting_order_cancel_reasons(check: RestingOrderCheck) -> tuple[CancelReason, ...]:
    """Return cancellation advice only; does not cancel or amend an order."""
    if not isinstance(check, RestingOrderCheck):
        raise TimingError("Expected typed resting-order check")
    reasons: list[CancelReason] = []
    if (check.side == "buy" and check.fair_value <= check.limit_price) or (
        check.side == "sell" and check.fair_value >= check.limit_price
    ):
        reasons.append(CancelReason.FAIR_VALUE_THROUGH_ORDER)
    if check.age_seconds >= check.maximum_age_seconds:
        reasons.append(CancelReason.STALE)
    if not check.strategy_wants_exposure:
        reasons.append(CancelReason.STRATEGY_WITHDREW)
    if not check.risk_still_acceptable:
        reasons.append(CancelReason.RISK_CHANGED)
    if not check.feed_healthy:
        reasons.append(CancelReason.FEED_DEGRADED)
    if check.phase_cutoff_reached:
        reasons.append(CancelReason.PHASE_CUTOFF)
    return tuple(reasons)


class ExecutionStyle(StrEnum):
    MAKER = "maker"
    TAKER = "taker"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class MakerTakerInputs:
    executable_net_edge_after_depth: Decimal
    resting_net_edge: Decimal
    minimum_edge: Decimal
    visible_depth: Decimal
    proposed_size: Decimal
    fair_value_stable: bool

    def __post_init__(self) -> None:
        if not all(
            _amount(value)
            for value in (
                self.minimum_edge,
                self.visible_depth,
                self.proposed_size,
            )
        ):
            raise TimingError("Maker/taker amounts must be bounded nonnegative Decimals")
        if any(
            not isinstance(edge, Decimal) or not _amount(edge.copy_abs())
            for edge in (
                self.executable_net_edge_after_depth,
                self.resting_net_edge,
            )
        ):
            raise TimingError("Maker/taker edges must be bounded Decimals")
        if self.proposed_size == 0:
            raise TimingError("Proposed size must be positive")
        if type(self.fair_value_stable) is not bool:
            raise TimingError("Fair-value stability must be explicit")


def choose_execution_style(inputs: MakerTakerInputs) -> ExecutionStyle:
    """Select a research execution style; it returns no venue order command."""
    if not isinstance(inputs, MakerTakerInputs):
        raise TimingError("Expected typed maker/taker inputs")
    if (
        inputs.executable_net_edge_after_depth > inputs.minimum_edge
        and inputs.visible_depth >= inputs.proposed_size
    ):
        return ExecutionStyle.TAKER
    if inputs.fair_value_stable and inputs.resting_net_edge > inputs.minimum_edge:
        return ExecutionStyle.MAKER
    return ExecutionStyle.WAIT
