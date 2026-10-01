"""Read-only known-order recovery linked to the durable original command."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from susqali.adapters.public_http import PublicReadError
from susqali.adapters.susq.expiry import ExpiryReader, read_expiry_witness
from susqali.adapters.susq.order_reads import OrderReader, read_order_witness
from susqali.adapters.susq.readonly import SusqContractError
from susqali.domain.values import Identifier, utc
from susqali.execution.intent_store import (
    DurableIntent,
    IntentStoreError,
    SQLiteIntentStore,
    recovery_snapshot,
)
from susqali.execution.orders import OrderStatus


@dataclass(frozen=True, slots=True, repr=False)
class RecoveryCheck:
    intent: DurableIntent
    reason: str
    order_submission_available: bool = False
    account_reconciled: bool = False


def recover_known_order(
    store: SQLiteIntentStore,
    reader: OrderReader,
    local_id: Identifier,
    source: Identifier,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> RecoveryCheck:
    prior = store.latest(local_id)
    if prior is None:
        raise IntentStoreError("intent_not_found")
    if prior.state.status in (OrderStatus.SUBMITTED, OrderStatus.CANCEL_REQUESTED):
        restart = Identifier("restart-" + hashlib.sha256(source.value.encode()).hexdigest())
        prior = store.recover_inflight(local_id, restart, at=utc(clock()))
    if prior.state.status not in (OrderStatus.UNKNOWN, OrderStatus.RECONCILIATION_REQUIRED):
        return RecoveryCheck(prior, "order_already_resolved")
    if prior.state.venue_order_id is None:
        return RecoveryCheck(prior, "original_acknowledgement_identity_required")
    if prior.command.tournament_id is None:
        raise IntentStoreError("intent_scope_required")
    try:
        witness = read_order_witness(
            reader,
            order_id=int(prior.state.venue_order_id.value),
            tournament_id=prior.command.tournament_id.value,
            clock=clock,
        )
    except (SusqContractError, PublicReadError):
        return RecoveryCheck(prior, "authoritative_order_witness_unavailable")
    at = utc(clock())
    if (
        witness.order.expires_at is not None
        and witness.order.expires_at <= at
        and prior.expiry_witness is None
        and prior.cancellation_receipt is None
        and isinstance(reader, ExpiryReader)
    ):
        try:
            expiry = read_expiry_witness(reader, witness, clock=clock)
        except (SusqContractError, PublicReadError):
            return RecoveryCheck(prior, "authoritative_expiry_witness_unavailable")
        if expiry is not None:
            expiry_source = Identifier(
                "expiry-" + hashlib.sha256(source.value.encode()).hexdigest()
            )
            prior = store.record_expiry(
                local_id, expiry_source, expiry, at=utc(clock()), expected_revision=prior.revision
            )
            assert (
                prior.state.venue_order_id is not None and prior.command.tournament_id is not None
            )
            try:
                witness = read_order_witness(
                    reader,
                    order_id=int(prior.state.venue_order_id.value),
                    tournament_id=prior.command.tournament_id.value,
                    clock=clock,
                )
            except (SusqContractError, PublicReadError):
                return RecoveryCheck(prior, "authoritative_order_witness_unavailable")
            at = utc(clock())
    try:
        snapshot = recovery_snapshot(prior, witness, at=at)
    except IntentStoreError:
        return RecoveryCheck(prior, "order_witness_conflicts_or_unsupported")
    if snapshot is None:
        return RecoveryCheck(prior, "terminal_order_witness_incomplete")
    saved = store.reconcile(local_id, source, witness, at=at, expected_revision=prior.revision)
    if store.latest(local_id) != saved:
        raise IntentStoreError("intent_recovery_verification_conflict")
    return RecoveryCheck(saved, "known_order_lifecycle_recovered_account_proof_required")
