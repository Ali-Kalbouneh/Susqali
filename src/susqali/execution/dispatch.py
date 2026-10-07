"""Write-ahead submission orchestration with injected gates and transport.

No network transport or CLI enables this module. A production caller must supply
the live-stage, strategy, mapping, feed, scenario-risk and kill-switch gate. Cash
reservation alone is insufficient. Tests use an in-memory venue substitute.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from susqali.adapters.susq.receipts import placement_request_digest
from susqali.domain.values import Identifier, utc
from susqali.execution.intent_store import DurableIntent, SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import SQLiteStateStore
from susqali.execution.susq_orders import PreparedHttpRequest, build_place_order_request

_LOG = logging.getLogger(__name__)


class SubmissionError(RuntimeError):
    """Fixed errors only; transport details and account data remain private."""


class SubmissionNotSent(SubmissionError):
    """A trusted transport refused before opening the HTTP request.

    Never raise this after network I/O begins, including HTTP error responses.
    """


@dataclass(frozen=True, slots=True)
class SubmissionResponse:
    status: int
    body: bytes = field(repr=False)


SubmissionGate = Callable[[DurableIntent, datetime], None]
SubmissionTransport = Callable[[PreparedHttpRequest], SubmissionResponse]


def check_claimed_submission_state(
    store: SQLiteIntentStore, claimed: DurableIntent, *, at: datetime
) -> None:
    """Recheck durable cash/journal evidence, including at the HTTP authorization edge."""
    account = SQLiteStateStore(store.path).latest()
    if (
        claimed.state.status is not OrderStatus.SUBMITTED
        or claimed.cash_admission is None
        or account is None
        or account.revision != claimed.cash_admission.account_revision
        or not timedelta(0) <= utc(at) - account.snapshot.captured_at <= timedelta(seconds=5)
        or store.latest(claimed.state.order_id) != claimed
    ):
        raise SubmissionError("submission_state_changed_or_stale")


def dispatch_reserved_submission(
    store: SQLiteIntentStore,
    local_id: Identifier,
    *,
    gate: SubmissionGate,
    send: SubmissionTransport,
    clock: Callable[[], datetime],
) -> DurableIntent:
    """Send once after a durable claim; ambiguous outcomes retain all holds.

    Gate failures before the claim leave the intent unsent. Recheck the gate
    after claiming to observe a kill switch changed while waiting for the lock.
    Proven refusals before HTTP opens withdraw only this exact claim. Every
    uncertain transport outcome becomes UNKNOWN. A process death leaves SUBMITTED;
    startup recovery converts it to UNKNOWN without another send. Even a valid
    engine receipt remains UNKNOWN until scoped order/fill reads reconcile it.
    """
    prior = store.latest(local_id)
    if (
        prior is None
        or prior.cash_admission is None
        or prior.state.status is not OrderStatus.RISK_APPROVED
    ):
        raise SubmissionError("submission_reserved_intent_required")
    prepared_at = utc(clock())
    try:
        gate(prior, prepared_at)
    except Exception:
        raise SubmissionError("submission_gate_denied") from None
    request = build_place_order_request(prior.command, now=prepared_at)
    digest = placement_request_digest(prior.command, prepared_at=prepared_at)
    claimed = store.claim_submission(local_id, at=prepared_at, expected_revision=prior.revision)
    phase = "post_claim_gate"
    try:
        gate(claimed, utc(clock()))
        check_claimed_submission_state(store, claimed, at=utc(clock()))
        phase = "transport"
        response = send(request)
        phase = "response_validation"
        if (
            not isinstance(response, SubmissionResponse)
            or type(response.status) is not int
            or not 200 <= response.status < 300
            or type(response.body) is not bytes
            or not 0 < len(response.body) <= 5_000_000
        ):
            raise SubmissionError("submission_response_uncertain")
        phase = "receipt_ingestion"
        return store.placement_response(
            local_id,
            Identifier("receipt-" + uuid.uuid4().hex),
            response.body,
            request_sha256=digest,
            at=utc(clock()),
            expected_revision=claimed.revision,
        )
    except Exception as exc:
        if phase == "post_claim_gate" or (
            phase == "transport" and isinstance(exc, SubmissionNotSent)
        ):
            try:
                store.abandon_claimed_unsent(
                    local_id, at=utc(clock()), expected_revision=claimed.revision
                )
            except Exception:
                # A changed journal or failed durable withdrawal stays uncertain.
                pass
            else:
                _LOG.warning("submission_not_sent phase=%s", phase)
                raise SubmissionError("submission_not_sent_account_refresh_required") from None
        _LOG.warning("submission_requires_reconciliation phase=%s", phase)
        # Never interpret an HTTP error, broken receipt or lost connection as
        # proof of rejection. A concurrent recovery may already have advanced
        # this record; recover_inflight safely preserves that newer state.
        store.recover_inflight(
            local_id, Identifier("uncertain-" + uuid.uuid4().hex), at=utc(clock())
        )
        raise SubmissionError("submission_outcome_requires_reconciliation") from None
