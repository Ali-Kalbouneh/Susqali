"""Read-only production startup: recover the journal before a new account proof."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from susqali.adapters.susq.account_retry import RetryingAccountReads
from susqali.adapters.susq.order_reads import OrderReader
from susqali.app.account_probe import AccountReader, probe_account
from susqali.domain.values import Identifier, utc
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.recovery import recover_known_order
from susqali.execution.state_store import SQLiteStateStore, StoredSnapshot


class StartupReader(AccountReader, OrderReader, Protocol):
    pass


@dataclass(frozen=True, slots=True)
class CanaryStartupCheck:
    reason: str
    linked_account_fresh: bool = False
    recovered_orders: int = 0
    account: StoredSnapshot | None = field(default=None, repr=False)
    initial_balance: Decimal | None = field(default=None, repr=False)
    peak_equity_bound: Decimal | None = field(default=None, repr=False)
    order_submission_available: bool = field(default=False, init=False)

    def public_summary(self) -> dict[str, object]:
        return {
            "event": "canary_startup_checked",
            "reason": self.reason,
            "linked_account_fresh": self.linked_account_fresh,
            "recovered_orders": self.recovered_orders,
            "account_reconciled": False,
            "order_submission_available": False,
        }


def check_canary_startup(
    reader: StartupReader, path: Path, *, clock: Callable[[], datetime], allow_sales: bool = False
) -> CanaryStartupCheck:
    """Fresh linked BUY-budget evidence is necessary, never full live authority.

    Mark every interrupted send uncertain before making any network reads.
    Previously open orders need scoped recovery after downtime. Unknown identities
    and unused reservations require resolution; neither is resent or forgotten.
    Never reuse an old account proof when the new paired observation fails.
    """
    intents = SQLiteIntentStore(path)
    state = SQLiteStateStore(path)
    recovered = 0
    try:
        previous = state.latest()
        for saved in intents.all():
            source = Identifier("startup-" + uuid.uuid4().hex)
            if saved.state.status in (OrderStatus.SUBMITTED, OrderStatus.CANCEL_REQUESTED):
                intents.recover_inflight(saved.state.order_id, source, at=utc(clock()))
            elif saved.state.status in (OrderStatus.ACKNOWLEDGED, OrderStatus.PARTIALLY_FILLED):
                # Downtime makes the old lifecycle observation unverified; this
                # does not assert that a particular economic field changed.
                intents.event(
                    saved.state.order_id,
                    source,
                    OrderEvent(OrderEventKind.RECONCILIATION_MISMATCH),
                    at=utc(clock()),
                    expected_revision=saved.revision,
                )
        for saved in intents.all():
            if saved.state.status in (OrderStatus.PLANNED, OrderStatus.RISK_APPROVED):
                return CanaryStartupCheck(
                    "unsent_reservation_requires_resolution", recovered_orders=recovered
                )
            if saved.state.status in (OrderStatus.UNKNOWN, OrderStatus.RECONCILIATION_REQUIRED):
                checked = recover_known_order(
                    intents,
                    reader,
                    saved.state.order_id,
                    Identifier("startup-read-" + uuid.uuid4().hex),
                    clock=clock,
                )
                if checked.intent.state.status in (
                    OrderStatus.UNKNOWN,
                    OrderStatus.RECONCILIATION_REQUIRED,
                ):
                    return CanaryStartupCheck(checked.reason, recovered_orders=recovered)
                recovered += 1
        journal = intents.all()
        result = probe_account(
            RetryingAccountReads(reader),
            economic=True,
            parallel=True,
            purchase_store=state,
            intent_store=intents,
            allow_sales=allow_sales,
        )
        current = state.latest()
        if (
            result.get("linked_purchase_budget_verified") is not True
            or (allow_sales and result.get("cash_trades_verified") is not True)
            or (
                allow_sales
                and any(
                    key not in result
                    or not Decimal(str(result[key])).is_finite()
                    or Decimal(str(result[key])) < 0
                    for key in ("initial_balance", "peak_equity_bound")
                )
            )
            or result.get("stable_bracketed_reads") is not True
            or result.get("purchase_ledger_persisted") is not True
            or result.get("unresolved_orders") is not False
            or current is None
            or result.get("purchase_state_revision") != current.revision
            or intents.all() != journal
            or (previous is not None and current.revision <= previous.revision)
            or not timedelta(0)
            <= utc(clock()) - current.snapshot.captured_at
            <= timedelta(seconds=5)
        ):
            return CanaryStartupCheck(
                "fresh_linked_account_proof_required", recovered_orders=recovered
            )
        return CanaryStartupCheck(
            "linked_budget_verified_other_live_gates_required",
            True,
            recovered,
            current,
            Decimal(str(result["initial_balance"])) if "initial_balance" in result else None,
            Decimal(str(result["peak_equity_bound"])) if "peak_equity_bound" in result else None,
        )
    except Exception:
        # Preserve all journal/account records. Neither private exceptions nor
        # an old successful snapshot establish current operating readiness.
        return CanaryStartupCheck(
            "startup_recovery_or_account_unavailable", recovered_orders=recovered
        )
