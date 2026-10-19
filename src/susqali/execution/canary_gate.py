"""Recheck a frozen first-order financial plan before and after its send claim.

This supplies the financial portion of the mandatory submission gate. The caller
still supplies reviewed stage/model/mapping authority and current control state.
It is not a live entry point and does not promote research inputs into authority.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from susqali.domain.market_state import CanonicalMarketState, StreamState
from susqali.domain.values import Venue, utc
from susqali.execution.canary_plan import FirstCanaryPlan
from susqali.execution.dispatch import SubmissionError, SubmissionGate
from susqali.execution.intent_store import DurableIntent
from susqali.finance.decision import FinanceDisposition, evaluate_financial_decision


def first_canary_financial_gate(
    plan: FirstCanaryPlan,
    *,
    read_state: Callable[[], CanonicalMarketState],
    kill_switch: Callable[[], bool],
    authority_gate: SubmissionGate,
) -> SubmissionGate:
    """Bind exact original evidence and rerun financial risk at actual send time.

    A changed or disconnected required quote needs a new plan, even if a reused
    event ID or an apparently better price hides the change. Unrelated markets
    may update. Reruns use the frozen pre-plan timing history, never count the
    same observation as new persistence or alter the original command. Account
    revision, freshness and the one-send claim remain the dispatcher's checks.
    """

    def sources(state: CanonicalMarketState) -> tuple[StreamState, ...]:
        held_markets = {p.market for p in plan.inputs.portfolio_snapshot.positions}
        return tuple(
            stream
            for stream in state.streams
            if (
                stream.market == plan.inputs.market
                and stream.key.venue in (Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ)
            )
            or (stream.market in held_markets and stream.key.venue is Venue.SUSQ)
        )

    def gate(saved: DurableIntent, at: datetime) -> None:
        at = utc(at)
        authority_gate(saved, at)
        original = plan.decision.intent
        if (
            at < plan.reserved.prepared_at
            or saved.command != plan.reserved.command
            or saved.provenance != plan.reserved.provenance
            or saved.cash_admission != plan.reserved.cash_admission
            or saved.state.order_id != plan.reserved.state.order_id
            or saved.prepared_at != plan.reserved.prepared_at
            or plan.reserved.cash_admission is None
            or original is None
            or evaluate_financial_decision(plan.inputs) != plan.decision
        ):
            raise SubmissionError("first_canary_plan_binding_changed")
        current = read_state()
        if not isinstance(current, CanonicalMarketState) or sources(current) != sources(
            plan.inputs.state
        ):
            raise SubmissionError("first_canary_source_evidence_changed")
        held_markets = {p.market for p in plan.inputs.portfolio_snapshot.positions}
        if any(
            stream.quote is None
            or not stream.quote.is_fresh(at, plan.inputs.edge_config.maximum_age_ms)
            for stream in sources(current)
            if stream.market in held_markets and stream.key.venue is Venue.SUSQ
        ):
            raise SubmissionError("first_canary_position_mark_stale")
        # Missing, unreadable or non-boolean control state cannot mean 'off'.
        if kill_switch() is not False:
            raise SubmissionError("first_canary_kill_switch_not_clear")
        checked = evaluate_financial_decision(replace(plan.inputs, state=current, evaluated_at=at))
        candidate = checked.intent
        command = saved.command
        if (
            checked.disposition is not FinanceDisposition.PROPOSE
            or candidate is None
            or candidate.side.value != command.side.value
            or candidate.action.value != command.action.value
            or candidate.limit_price != command.limit_price
            or candidate.quantity != command.quantity
            or len(candidate.opportunity.required_legs) != 1
            or candidate.opportunity.required_legs[0].venue_market_id != command.exchange_id
            or saved.provenance.decision_id != original.timing_intent.intent_id
        ):
            raise SubmissionError("first_canary_financial_recheck_denied")

    return gate
