"""Bounded order session with fresh account checks and an injected live edge.

Default operation is shadow: no reservations, send factories or order requests.
The runner does not approve mappings/models or supply a live-stage authority gate.
"""

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from susqali.app.canary_startup import StartupReader, check_canary_startup
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, MarketKey, utc
from susqali.execution.account_finance import MarketBindings, bind_account_financial_inputs
from susqali.execution.canary_cycle import attempt_first_canary
from susqali.execution.canary_gate import first_canary_financial_gate
from susqali.execution.canary_plan import (
    FirstCanaryPlan,
    bind_first_canary_inputs,
    prepare_first_canary,
)
from susqali.execution.dispatch import (
    SubmissionGate,
    SubmissionTransport,
    check_claimed_submission_state,
)
from susqali.execution.intent_store import DurableIntent, IntentProvenance, SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import StoredSnapshot
from susqali.execution.susq_orders import IdempotencyKey
from susqali.finance.decision import (
    FinanceDisposition,
    FinancialDecisionRequest,
    evaluate_financial_decision,
)
from susqali.finance.recording import RuntimeEvaluation as RuntimeEvaluation
from susqali.operations.canary_config import CanaryPolicy
from susqali.strategy.timing import DecisionHistory


async def _blocking[T, **P](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Do not outlive a session while committing account/audit/send state."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


@dataclass(frozen=True, slots=True, repr=False)
class CanaryCandidate:
    inputs: FinancialDecisionRequest
    exchange_id: Identifier
    tournament_id: Identifier
    mapping_hash: str
    model_hash: str
    fee_reserve: Decimal
    expiration_at: datetime

    def __post_init__(self) -> None:
        if (
            not isinstance(self.inputs, FinancialDecisionRequest)
            or not isinstance(self.exchange_id, Identifier)
            or not self.exchange_id.value.isascii()
            or not self.exchange_id.value.isdecimal()
            or not 0 < int(self.exchange_id.value) < 2**63
            or str(int(self.exchange_id.value)) != self.exchange_id.value
            or not isinstance(self.tournament_id, Identifier)
            or re.fullmatch(
                r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", self.tournament_id.value
            )
            is None
            or not isinstance(self.fee_reserve, Decimal)
            or not self.fee_reserve.is_finite()
            or not 0 <= self.fee_reserve <= 100
        ):
            raise ValueError("canary_candidate_configuration_invalid")
        IntentProvenance(
            Identifier("candidate-validation"), "0" * 64, self.mapping_hash, self.model_hash, 1
        )
        object.__setattr__(self, "expiration_at", utc(self.expiration_at))


@dataclass(frozen=True, slots=True)
class CanarySessionResult:
    reason: str
    account_checks: int
    evaluations: int
    attempts: int
    shadow: bool
    live_ready: bool = field(default=False, init=False)


CandidateFactory = Callable[[StoredSnapshot, datetime], CanaryCandidate | None]


def source_observation_id(
    state: CanonicalMarketState, market: MarketKey, strategy: Identifier
) -> Identifier:
    """Count actual source observations, never polling ticks, for persistence."""
    sources = []
    for stream in sorted(
        state.streams, key=lambda item: (item.key.venue, item.key.venue_market_id.value)
    ):
        if stream.market != market:
            continue
        q = stream.quote
        sources.append(
            [
                stream.key.venue.value,
                stream.key.venue_market_id.value,
                stream.synchronized,
                None
                if q is None
                else [
                    q.event_id.value,
                    q.best_bid.ticks if q.best_bid is not None else None,
                    q.best_ask.ticks if q.best_ask is not None else None,
                    str(q.bid_size),
                    str(q.ask_size),
                    q.event_timestamp.isoformat(),
                    q.status.value,
                    q.sequence,
                ],
            ]
        )
    payload = json.dumps([market.stable_key(), strategy.value, sources], separators=(",", ":"))
    return Identifier("runtime-source:" + hashlib.sha256(payload.encode()).hexdigest())


async def run_first_canary_session(
    reader: StartupReader,
    path: Path,
    policy: CanaryPolicy,
    *,
    candidate_factory: CandidateFactory,
    read_state: Callable[[], CanonicalMarketState],
    kill_switch: Callable[[], bool],
    record_evaluation: Callable[[RuntimeEvaluation], None],
    clock: Callable[[], datetime],
    duration_seconds: int = 300,
    poll_seconds: int = 15,
    maximum_cycles: int = 120,
    submission_enabled: bool = False,
    authority_gate: SubmissionGate | None = None,
    send_factory: Callable[[FirstCanaryPlan, SubmissionGate], SubmissionTransport] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    market_bindings: MarketBindings | None = None,
    maximum_attempts: int = 1,
    manage_open_orders: Callable[[tuple[DurableIntent, ...], datetime], None] | None = None,
) -> CanarySessionResult:
    """Refresh, evaluate, audit and optionally submit within immutable limits.

    Blocking account/order I/O runs off the feed event loop. The default stops
    planning after the first claimed order. Explicit market bindings enable
    position-aware decisions after terminal orders and fresh linked proof. The
    required audit callback must succeed before reserving/sending. A callback
    failure halts the session with fixed public classification.
    """
    if (
        type(duration_seconds) is not int
        or not 1 <= duration_seconds <= 1800
        or type(poll_seconds) is not int
        or not 15 <= poll_seconds <= 60
        or type(maximum_cycles) is not int
        or not 1 <= maximum_cycles <= 120
        or type(submission_enabled) is not bool
        or type(maximum_attempts) is not int
        or not 1 <= maximum_attempts <= 120
        or (market_bindings is None and maximum_attempts != 1)
        or (submission_enabled and (authority_gate is None or send_factory is None))
    ):
        raise ValueError("canary_session_configuration_invalid")
    deadline = monotonic() + duration_seconds
    checks = evaluations = attempts = 0
    histories: dict[tuple[MarketKey, Identifier], DecisionHistory] = {}
    reason = "session_limit_reached"
    store = SQLiteIntentStore(path)

    def bounded_authority(saved: DurableIntent, at: datetime) -> None:
        if monotonic() >= deadline or kill_switch() is not False or authority_gate is None:
            raise ValueError("canary_session_control_denied")
        authority_gate(saved, at)

    try:
        for cycle in range(maximum_cycles):
            if monotonic() >= deadline:
                break
            if kill_switch() is not False:
                reason = "kill_switch_not_clear_existing_orders_require_recovery"
                break
            checked = await _blocking(
                check_canary_startup,
                reader,
                path,
                clock=clock,
                **({"allow_sales": True} if policy.cash.allow_sales else {}),
            )
            checks += 1
            if monotonic() >= deadline:
                break
            journal = store.all()
            if not checked.linked_account_fresh or checked.account is None:
                reason = "fresh_account_or_recovery_required"
                if checked.reason in (
                    "unsent_reservation_requires_resolution",
                    "original_acknowledgement_identity_required",
                ):
                    break
            elif market_bindings is None and (
                checked.account.snapshot.positions
                or any(not item.unsent_abandonment_verified for item in journal)
            ):
                # No replacement order after a receipt, timeout, restart or fill.
                reason = "first_order_monitoring_only"
            elif any(
                not item.unsent_abandonment_verified
                and item.state.status
                not in (
                    OrderStatus.FILLED,
                    OrderStatus.CANCELLED,
                    OrderStatus.EXPIRED,
                    OrderStatus.REJECTED,
                )
                for item in journal
            ):
                reason = "known_open_orders_require_management"
                if manage_open_orders is not None:
                    await _blocking(manage_open_orders, journal, utc(clock()))
            elif attempts >= maximum_attempts:
                reason = "session_attempt_limit_monitoring_only"
            else:
                at = utc(clock())
                candidate = await _blocking(candidate_factory, checked.account, at)
                if candidate is not None:
                    at = utc(clock())
                    current = read_state()
                    state = CanonicalMarketState(
                        tuple(
                            stream
                            for stream in current.streams
                            if market_bindings is not None
                            or stream.market == candidate.inputs.market
                        )
                    )
                    key = (candidate.inputs.market, candidate.inputs.strategy_id)
                    if key not in histories and len(histories) >= 1000:
                        raise ValueError("canary_session_history_limit")
                    template = replace(
                        candidate.inputs,
                        state=state,
                        observation_id=source_observation_id(state, *key),
                        decision_history=histories.get(key, DecisionHistory()),
                    )
                    inputs = (
                        bind_first_canary_inputs(template, checked.account, policy, at=at)
                        if market_bindings is None
                        else bind_account_financial_inputs(
                            template,
                            checked.account,
                            journal,
                            policy,
                            market_bindings,
                            at=at,
                            initial_balance=checked.initial_balance,
                            peak_equity_bound=checked.peak_equity_bound,
                        )
                    )
                    decision = evaluate_financial_decision(inputs)
                    await _blocking(
                        record_evaluation,
                        RuntimeEvaluation(
                            inputs,
                            decision,
                            checked.account.revision,
                            policy.configuration_hash,
                            candidate.mapping_hash,
                            candidate.model_hash,
                        ),
                    )
                    histories[key] = decision.history
                    evaluations += 1
                    reason = (
                        "shadow_evaluation"
                        if not submission_enabled
                        else "financial_wait_or_rejection"
                    )
                    if submission_enabled and decision.disposition is FinanceDisposition.PROPOSE:
                        assert decision.intent is not None and send_factory is not None
                        if monotonic() >= deadline or kill_switch() is not False:
                            reason = "session_control_changed_before_reservation"
                            break
                        identity = "runtime-" + uuid.uuid4().hex
                        plan = prepare_first_canary(
                            store,
                            inputs,
                            checked.account,
                            policy,
                            execution_market=inputs.market,
                            exchange_id=candidate.exchange_id,
                            tournament_id=candidate.tournament_id,
                            local_id=Identifier(identity),
                            idempotency_key=IdempotencyKey(identity),
                            provenance=IntentProvenance(
                                decision.intent.timing_intent.intent_id,
                                policy.configuration_hash,
                                candidate.mapping_hash,
                                candidate.model_hash,
                                checked.account.revision,
                            ),
                            fee_reserve=candidate.fee_reserve,
                            expiration_at=candidate.expiration_at,
                            at=at,
                            market_bindings=market_bindings,
                        )
                        financial_gate = first_canary_financial_gate(
                            plan,
                            read_state=read_state,
                            kill_switch=kill_switch,
                            authority_gate=bounded_authority,
                        )

                        def final_gate(
                            saved: DurableIntent,
                            at: datetime,
                            bound: SubmissionGate = financial_gate,
                        ) -> None:
                            bound(saved, at)
                            check_claimed_submission_state(store, saved, at=utc(clock()))

                        # Factory construction performs no I/O. The fixed-host
                        # transport uses this gate in its final authorize callback.
                        send = send_factory(plan, final_gate)
                        result = await _blocking(
                            attempt_first_canary,
                            store,
                            plan,
                            read_state=read_state,
                            kill_switch=kill_switch,
                            authority_gate=bounded_authority,
                            send=send,
                            clock=clock,
                        )
                        attempts += 1
                        reason = result.reason
            if cycle + 1 == maximum_cycles:
                break
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            await sleeper(min(poll_seconds, remaining))
        return CanarySessionResult(reason, checks, evaluations, attempts, not submission_enabled)
    except Exception:
        # All durable claims/holds survive. No error string, account value or
        # callback-supplied content reaches the public session report.
        return CanarySessionResult(
            "session_error_requires_recovery", checks, evaluations, attempts, not submission_enabled
        )
