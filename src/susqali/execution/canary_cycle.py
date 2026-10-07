"""One first-canary attempt; never retry ambiguous sends or enable a live mode."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import utc
from susqali.execution.canary_gate import first_canary_financial_gate
from susqali.execution.canary_plan import FirstCanaryPlan
from susqali.execution.dispatch import (
    SubmissionGate,
    SubmissionTransport,
    dispatch_reserved_submission,
)
from susqali.execution.intent_store import DurableIntent, SQLiteIntentStore


@dataclass(frozen=True, slots=True)
class CanaryAttempt:
    reason: str
    intent: DurableIntent | None = field(default=None, repr=False)
    retry_available: bool = field(default=False, init=False)


def attempt_first_canary(
    store: SQLiteIntentStore,
    plan: FirstCanaryPlan,
    *,
    read_state: Callable[[], CanonicalMarketState],
    kill_switch: Callable[[], bool],
    authority_gate: SubmissionGate,
    send: SubmissionTransport,
    clock: Callable[[], datetime],
) -> CanaryAttempt:
    """Compose finance and dispatch, withdrawing only an unchanged unsent plan.

    The injected authority gate remains mandatory; there is no default permissive
    stage, model or mapping approval. After a pre-claim failure, release the exact
    original reservation using CAS. A concurrent claim or any changed journal
    record wins over abandonment. Fresh account proof and a new plan/key are
    required for another attempt. Process death retains startup recovery behavior.
    """
    gate = first_canary_financial_gate(
        plan, read_state=read_state, kill_switch=kill_switch, authority_gate=authority_gate
    )
    try:
        observed = dispatch_reserved_submission(
            store, plan.reserved.state.order_id, gate=gate, send=send, clock=clock
        )
        return CanaryAttempt("submitted_receipt_requires_reconciliation", observed)
    except Exception:
        # Never expose private callback/transport error strings. A valid receipt
        # or a timeout does not establish rejection, so both remain reserved.
        try:
            current = store.latest(plan.reserved.state.order_id)
            if current is not None and current.unsent_abandonment_verified:
                return CanaryAttempt("unsent_plan_abandoned_account_refresh_required", current)
            if current == plan.reserved:
                abandoned = store.abandon_unsent(
                    current.state.order_id,
                    at=utc(clock()),
                    expected_revision=current.revision,
                )
                return CanaryAttempt("unsent_plan_abandoned_account_refresh_required", abandoned)
            return CanaryAttempt("changed_or_uncertain_order_requires_recovery", current)
        except Exception:
            return CanaryAttempt("intent_state_unavailable_or_changed")
