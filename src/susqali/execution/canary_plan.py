"""Bind a freshly evaluated first-canary proposal to durable cash admission.

The default prepares one order from a flat account; explicit bindings retain
verified holdings for subsequent proposals. It neither promotes a strategy nor
grants submission authority. Production callers still need the reviewed mapping,
model and live-stage controls required by the submission coordinator.
"""

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Context, Decimal, localcontext

from susqali.domain.values import Identifier, MarketKey, utc
from susqali.execution.account_finance import MarketBindings, bind_account_financial_inputs
from susqali.execution.intent_store import DurableIntent, IntentProvenance, SQLiteIntentStore
from susqali.execution.state_store import StoredSnapshot
from susqali.execution.susq_orders import IdempotencyKey, OrderAction, PlaceOrderCommand
from susqali.finance.decision import (
    FinanceDisposition,
    FinancialDecision,
    FinancialDecisionRequest,
    evaluate_financial_decision,
)
from susqali.operations.canary_config import CanaryPolicy
from susqali.risk.engine import RiskLimits, RiskSnapshot
from susqali.risk.portfolio import ContractSide, PortfolioSnapshot


class CanaryPlanError(ValueError):
    """Fixed plan refusal classifications; no account amounts in errors."""


@dataclass(frozen=True, slots=True, repr=False)
class FirstCanaryPlan:
    decision: FinancialDecision
    reserved: DurableIntent
    inputs: FinancialDecisionRequest
    submission_authorized: bool = field(default=False, init=False)


def bind_first_canary_inputs(
    inputs: FinancialDecisionRequest,
    account: StoredSnapshot,
    policy: CanaryPolicy,
    *,
    at: datetime,
) -> FinancialDecisionRequest:
    """Apply actual flat-account cash and immutable first-run limits; no authority."""
    return replace(
        inputs,
        evaluated_at=utc(at),
        account_as_of=account.snapshot.captured_at,
        account_reconciled=True,
        risk_snapshot=RiskSnapshot(account.snapshot.balance),
        risk_limits=RiskLimits(
            min(inputs.risk_limits.maximum_order_notional, policy.cash.maximum_order_notional),
            min(inputs.risk_limits.maximum_contract_notional, policy.cash.maximum_gross_exposure),
            max(inputs.risk_limits.minimum_free_balance, policy.cash.minimum_cash),
        ),
        portfolio_snapshot=PortfolioSnapshot(
            (),
            account.snapshot.balance,
            account.snapshot.balance,
            Decimal(0),
            inputs.portfolio_snapshot.kill_switch_active,
        ),
    )


def prepare_first_canary(
    store: SQLiteIntentStore,
    inputs: FinancialDecisionRequest,
    account: StoredSnapshot,
    policy: CanaryPolicy,
    *,
    execution_market: MarketKey,
    exchange_id: Identifier,
    tournament_id: Identifier,
    local_id: Identifier,
    idempotency_key: IdempotencyKey,
    provenance: IntentProvenance,
    fee_reserve: Decimal,
    expiration_at: datetime,
    at: datetime,
    market_bindings: MarketBindings | None = None,
) -> FirstCanaryPlan:
    """Reevaluate at the actual planning time, then atomically reserve exact size.

    Do not borrow hypothetical balances from a research template. First-canary
    scope requires no positions or previously sent orders; only proven abandoned
    unsent plans may remain in the freshly checked local history. Durable admission
    verifies linked financial evidence, its checksum and latest revision under
    the write lock before any reservation can commit. Market identifiers must
    be supplied by the reviewed mapping; this function performs no matching.
    """
    at = utc(at)
    journal = store.all()
    if (
        execution_market != inputs.market
        or (market_bindings is None and bool(account.snapshot.positions))
        or (
            market_bindings is None
            and any(not item.unsent_abandonment_verified for item in journal)
        )
        or (
            market_bindings is not None
            and (
                exchange_id not in market_bindings
                or market_bindings[exchange_id][1] != execution_market
            )
        )
        or account.snapshot.orders != tuple(item.state for item in journal)
        or provenance.account_revision != account.revision
        or provenance.configuration_hash != policy.configuration_hash
        or inputs.portfolio_limits.maximum_gross_exposure > policy.cash.maximum_gross_exposure
        or inputs.portfolio_limits.maximum_scenario_loss > policy.cash.maximum_gross_exposure
    ):
        raise CanaryPlanError("first_canary_scope_or_policy_mismatch")
    # Reconciliation here describes only the linked purchase-budget scope.
    # The subsequent reserve validates that proof; it is not a global lifecycle
    # reconciliation claim or permission to place the research proposal.
    current = (
        bind_first_canary_inputs(inputs, account, policy, at=at)
        if market_bindings is None
        else bind_account_financial_inputs(inputs, account, journal, policy, market_bindings, at=at)
    )
    decision = evaluate_financial_decision(current)
    if decision.disposition is not FinanceDisposition.PROPOSE or decision.intent is None:
        raise CanaryPlanError("first_canary_financial_gates_not_ready")
    candidate = decision.intent
    if (
        len(candidate.opportunity.required_legs) != 1
        or candidate.opportunity.required_legs[0].venue_market_id != exchange_id
    ):
        raise CanaryPlanError("first_canary_execution_quote_identity_mismatch")
    with localcontext(Context(prec=80)):
        required_loss = fee_reserve + (
            candidate.limit_price.cost(candidate.quantity)
            if candidate.action.value == "buy"
            else Decimal(0)
        )
        if candidate.risk_decision.order_worst_case_loss < required_loss:
            raise CanaryPlanError("first_canary_fee_reserve_not_in_financial_risk")
    if provenance.decision_id != candidate.timing_intent.intent_id:
        raise CanaryPlanError("first_canary_decision_identity_mismatch")
    command = PlaceOrderCommand(
        idempotency_key,
        exchange_id,
        ContractSide(candidate.side.value),
        OrderAction(candidate.action.value),
        candidate.quantity,
        candidate.limit_price,
        expiration_at,
        tournament_id,
    )
    reserved = store.reserve(
        local_id,
        command,
        provenance,
        account,
        policy.cash,
        fee_reserve=fee_reserve,
        at=at,
    )
    return FirstCanaryPlan(decision, reserved, current)
