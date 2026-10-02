"""Write-ahead cancellation of a known order; no CLI or default live authority."""

import re
import uuid
from collections.abc import Callable
from datetime import datetime

from susqali.domain.values import Identifier, utc
from susqali.execution.dispatch import SubmissionGate, SubmissionResponse, SubmissionTransport
from susqali.execution.intent_store import DurableIntent, SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.susq_orders import build_cancel_order_request


class CancellationError(RuntimeError):
    pass


def dispatch_known_cancellation(
    store: SQLiteIntentStore,
    local_id: Identifier,
    *,
    gate: SubmissionGate,
    send: SubmissionTransport,
    clock: Callable[[], datetime],
) -> DurableIntent:
    """Cancel once, retaining holds until scoped order/fill recovery confirms them.

    The required gate owns stage authorization and the known order's venue scope.
    Cancellation reduces exposure and does not need a fresh account cash proof.
    A timeout, conflicting receipt or process death never releases reservations.
    """
    prior = store.latest(local_id)
    if (
        prior is None
        or prior.state.status not in (OrderStatus.ACKNOWLEDGED, OrderStatus.PARTIALLY_FILLED)
        or prior.state.venue_order_id is None
        or re.fullmatch(r"[0-9]{1,19}", prior.state.venue_order_id.value) is None
        or not 0 < int(prior.state.venue_order_id.value) < 2**63
        or prior.command.tournament_id is None
        or re.fullmatch(
            r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", prior.command.tournament_id.value
        )
        is None
    ):
        raise CancellationError("cancellation_known_order_required")
    at = utc(clock())
    try:
        gate(prior, at)
    except Exception:
        raise CancellationError("cancellation_gate_denied") from None
    request = build_cancel_order_request(prior.state.venue_order_id)
    claimed = store.claim_cancellation(local_id, at=at, expected_revision=prior.revision)
    try:
        gate(claimed, utc(clock()))
        if store.latest(local_id) != claimed:
            raise CancellationError("cancellation_state_changed")
        response = send(request)
        if (
            not isinstance(response, SubmissionResponse)
            or type(response.status) is not int
            or response.status != 200
            or type(response.body) is not bytes
            or not 0 < len(response.body) <= 5_000_000
        ):
            raise CancellationError("cancellation_response_uncertain")
        return store.cancellation_response(
            local_id,
            Identifier("cancel-receipt-" + uuid.uuid4().hex),
            response.body,
            at=utc(clock()),
            expected_revision=claimed.revision,
        )
    except Exception:
        store.recover_inflight(
            local_id, Identifier("cancel-uncertain-" + uuid.uuid4().hex), at=utc(clock())
        )
        raise CancellationError("cancellation_outcome_requires_reconciliation") from None
