"""Connect the existing feed, financial, account and first-order controllers."""

import asyncio
import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.public_http import PublicHttpTransport
from susqali.adapters.streaming import utc_now
from susqali.adapters.susq.cancel_transport import TournamentCancellationTransport
from susqali.adapters.susq.catalog import read_tournament_catalog
from susqali.adapters.susq.http import TournamentReadTransport
from susqali.adapters.susq.order_transport import TournamentOrderTransport
from susqali.adapters.susq.realtime import tournament_identity
from susqali.app.canary_runtime import (
    CanaryCandidate,
    CanarySessionResult,
    run_first_canary_session,
)
from susqali.app.canary_startup import check_canary_startup
from susqali.app.competition_connected import capture_competition_connected
from susqali.app.connected_canary import run_connected_canary
from susqali.app.rule_probe import probe_rules
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Quantity, Venue
from susqali.execution.account_finance import AccountFinanceError, bind_account_financial_inputs
from susqali.execution.canary_plan import FirstCanaryPlan
from susqali.execution.cancellation import dispatch_known_cancellation
from susqali.execution.dispatch import SubmissionGate, SubmissionTransport
from susqali.execution.intent_store import DurableIntent, SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import StoredSnapshot
from susqali.finance.decision import FinancialDecisionRequest, evaluate_financial_decision
from susqali.operations.canary_config import load_canary_policy
from susqali.operations.capture_markets import CaptureMarket, load_capture_markets
from susqali.operations.competition_markets import load_competition_markets
from susqali.operations.research_config import load_research_config
from susqali.operations.secrets import load_aws_api_credential, load_aws_secret_text
from susqali.risk.engine import RiskLimits, RiskSnapshot
from susqali.risk.portfolio import JointOutcome, PortfolioLimits, PortfolioSnapshot
from susqali.storage.decisions import DecisionJournal
from susqali.strategy.timing import DecisionHistory, TimingPolicy
from susqali.valuation.edge import EdgeConfig, UncertaintyConfig
from susqali.valuation.reference import ReferenceBlendConfig


def reference_candidate(
    item: CaptureMarket,
    state: CanonicalMarketState,
    account: StoredSnapshot,
    at: datetime,
    *,
    tournament_id: str,
    mapping_hash: str,
    model_hash: str,
) -> CanaryCandidate | None:
    """Apply the existing reference-value engine to a one-share first order."""
    execution = tuple(
        s for s in state.streams if s.market == item.market and s.key.venue is Venue.SUSQ
    )
    if len(execution) != 1 or execution[0].quote is None or not execution[0].synchronized:
        return None
    inputs = FinancialDecisionRequest(
        observation_id=Identifier("production:selection"),
        strategy_id=Identifier("strategy:reference-value-v1"),
        market=item.market,
        state=state,
        evaluated_at=at,
        mapping_approved=True,
        mapping_penalty=Decimal("0.01"),
        requested_quantity=Quantity(1),
        maximum_decision_uncertainty=Decimal("0.25"),
        maximum_maker_disagreement=Decimal("0.10"),
        execution_plan_ready=True,
        has_conflicting_order=False,
        reference_config=ReferenceBlendConfig(
            5000,
            2500,
            Decimal("0.0001"),
            ((Venue.KALSHI, Decimal(1)), (Venue.POLYMARKET, Decimal(1))),
            50,
        ),
        # Age is a probability penalty of at most two cents within the hard
        # five-second bound, not a 0-to-1 probability error over five seconds.
        uncertainty_config=UncertaintyConfig(
            5000, Decimal("0.01"), Decimal(1), Decimal(1), Decimal("0.02"), Decimal("0.5"), 50
        ),
        # Provisional one-share allowance, not a measured venue fee schedule.
        edge_config=EdgeConfig(
            maximum_age_ms=5000,
            per_contract_cost=Decimal("0.01"),
            uncertainty_aversion=Decimal(1),
            minimum_edge=Decimal("0.02"),
            decimal_precision=50,
        ),
        timing_policy=TimingPolicy(Decimal("0.02"), 1, 0, 0),
        decision_history=DecisionHistory(),
        risk_snapshot=RiskSnapshot(account.snapshot.balance),
        risk_limits=RiskLimits(Decimal(100), Decimal(1000), Decimal(99000)),
        portfolio_snapshot=PortfolioSnapshot(
            (), account.snapshot.balance, account.snapshot.balance, Decimal(0)
        ),
        portfolio_memberships=(),
        portfolio_limits=PortfolioLimits(
            Decimal(1000), Decimal(1000), Decimal(1000), Decimal(1000)
        ),
        joint_outcomes=(
            JointOutcome(Identifier("binary:no"), frozenset()),
            JointOutcome(Identifier("binary:yes"), frozenset({item.market})),
        ),
        outcome_space_verified=True,
        account_as_of=account.snapshot.captured_at,
        account_reconciled=True,
    )
    return CanaryCandidate(
        inputs,
        execution[0].key.venue_market_id,
        Identifier(tournament_id),
        mapping_hash,
        model_hash,
        Decimal("0.01"),
        (at + timedelta(seconds=60)).replace(microsecond=at.microsecond // 1000 * 1000),
    )


async def run_production_bot(
    *,
    directory: Path,
    market_ids: tuple[str, ...],
    duration_seconds: int = 300,
    secret_name: str = "proj/Susqali",
    profile: str | None = "Susqali",
    region: str = "us-east-2",
    submission_enabled: bool = False,
    repeated_trading: bool = False,
) -> dict[str, object]:
    """Run the connected path in shadow by default; explicit execution is bounded."""
    if (
        type(submission_enabled) is not bool
        or type(repeated_trading) is not bool
        or type(duration_seconds) is not int
        or not 1 <= duration_seconds <= 1800
    ):
        raise ValueError("production_session_configuration_invalid")
    revision = os.environ.get("SUSQALI_RELEASE_REVISION", "")
    selected = load_capture_markets(market_ids, maximum_markets=224)
    policy = load_canary_policy()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / "account.sqlite3"
    decisions = DecisionJournal(
        directory / f"decisions-{uuid4().hex}.sqlite3", code_revision=revision
    )
    credential = await asyncio.to_thread(
        load_aws_api_credential,
        secret_name=secret_name,
        profile=profile,
        region=region,
        field_name="Susquehanna_API_KEY_ID",
    )
    key_id = await asyncio.to_thread(
        load_aws_secret_text,
        secret_name=secret_name,
        profile=profile,
        region=region,
        field_name="Kalshi_API_KEY_ID",
    )
    pem = await asyncio.to_thread(
        load_aws_secret_text,
        secret_name=secret_name,
        profile=profile,
        region=region,
        field_name="Kalshi_API_PRIVATE_KEY",
    )
    kalshi = KalshiCredentials.from_pem(key_id, pem)
    del key_id, pem
    reader = TournamentReadTransport(credential)
    catalog = await asyncio.to_thread(read_tournament_catalog, reader, "midterm-elections")
    tournament_id = await asyncio.to_thread(tournament_identity, credential, "midterm-elections")
    rules = []
    public = PublicHttpTransport()
    for item in selected:
        checked_rules = await asyncio.to_thread(probe_rules, item, public, reader, structure=True)
        if (
            checked_rules.get("identity_checks_passed") is not True
            or checked_rules.get("susq_structured_election_identity_verified") is not True
        ):
            raise ValueError("production_mapping_identity_unverified")
        rules.append(checked_rules)
    validated_at = utc_now()
    mapping_hash = hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()
    model_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    exchanges = {
        e.exchange_id.value
        for m in catalog.markets
        if m.market_id.value in market_ids
        for e in m.exchanges
        if e.option == "YES"
    }
    if len(exchanges) != len(selected):
        raise ValueError("production_exchange_scope_incomplete")
    selected_by_id = {item.susq_market_id: item for item in selected}
    bindings = {
        e.exchange_id: (m.market_id, selected_by_id[m.market_id.value].market)
        for m in catalog.markets
        if m.market_id.value in selected_by_id
        for e in m.exchanges
        if e.option == "YES"
    }
    store = SQLiteIntentStore(path)

    def killed() -> bool:
        return (directory / "HALT").exists()

    def authority(saved: DurableIntent, at: datetime) -> None:
        if (
            not submission_enabled
            or killed()
            or not validated_at <= at <= validated_at + timedelta(minutes=15)
            or saved.command.tournament_id != Identifier(tournament_id)
            or saved.command.exchange_id.value not in exchanges
            or saved.command.quantity != Quantity(1)
            or saved.provenance.mapping_hash != mapping_hash
            or saved.provenance.model_hash != model_hash
            or load_canary_policy().configuration_hash != policy.configuration_hash
        ):
            raise ValueError("production_authority_denied")

    def send_factory(plan: FirstCanaryPlan, gate: SubmissionGate) -> SubmissionTransport:
        def authorize() -> bool:
            saved = store.latest(plan.reserved.state.order_id)
            if saved is None:
                return False
            gate(saved, utc_now())
            return True

        return TournamentOrderTransport(
            credential,
            plan.reserved.command,
            authorize,
            utc_now,
            **({"allow_sales": True} if policy.cash.allow_sales else {}),
        )

    async def feed(
        publish: Callable[[CanonicalMarketState], None], halt: Callable[[], None]
    ) -> object:
        execution_catalog = replace(
            catalog,
            markets=tuple(m for m in catalog.markets if m.market_id.value in market_ids),
        )
        return await capture_competition_connected(
            directory / "feeds",
            duration_seconds,
            tuple(m for m in load_competition_markets() if m.susq_market_id in market_ids),
            selected,
            execution_catalog,
            tournament_id,
            load_research_config(Path("config/research.toml")),
            kalshi,
            credential,
            code_revision=revision,
            on_state=publish,
            on_fault=halt,
        )

    async def session(
        read_state: Callable[[], CanonicalMarketState], kill: Callable[[], bool]
    ) -> CanarySessionResult:
        def candidate(account: StoredSnapshot, at: datetime) -> CanaryCandidate | None:
            candidates = tuple(
                c
                for item in selected
                if (
                    c := reference_candidate(
                        item,
                        read_state(),
                        account,
                        at,
                        tournament_id=tournament_id,
                        mapping_hash=mapping_hash,
                        model_hash=model_hash,
                    )
                )
                is not None
            )
            if repeated_trading:
                bound = []
                for c in candidates:
                    try:
                        c = replace(
                            c,
                            inputs=bind_account_financial_inputs(
                                c.inputs, account, store.all(), policy, bindings, at=at
                            ),
                        )
                    except AccountFinanceError:
                        continue
                    proposed = evaluate_financial_decision(c.inputs).intent
                    if proposed is not None and any(
                        p.exchange_id == c.exchange_id
                        and p.quantity > 0
                        and p.side.value != proposed.side.value
                        for p in account.snapshot.positions
                    ):
                        c = replace(c, inputs=replace(c.inputs, has_conflicting_order=True))
                    bound.append(c)
                candidates = tuple(bound)

            def edge(c: CanaryCandidate) -> tuple[bool, Decimal]:
                decision = evaluate_financial_decision(c.inputs)
                if decision.intent is None:
                    return False, Decimal(-1)
                return decision.intent.action.value == "sell", decision.intent.net_edge

            return max(candidates, key=edge, default=None)

        return await run_first_canary_session(
            reader,
            path,
            policy,
            candidate_factory=candidate,
            read_state=read_state,
            kill_switch=kill,
            record_evaluation=decisions.record,
            clock=utc_now,
            duration_seconds=duration_seconds,
            submission_enabled=submission_enabled,
            authority_gate=authority if submission_enabled else None,
            send_factory=send_factory if submission_enabled else None,
            market_bindings=bindings if repeated_trading else None,
            maximum_attempts=120 if repeated_trading else 1,
            manage_open_orders=cancel_open_orders
            if submission_enabled and repeated_trading
            else None,
        )

    def cancel_open_orders(journal: tuple[DurableIntent, ...], at: datetime) -> None:
        for saved in journal:
            if (
                saved.state.status not in (OrderStatus.ACKNOWLEDGED, OrderStatus.PARTIALLY_FILLED)
                or saved.state.venue_order_id is None
            ):
                continue

            def cancel_gate(current: DurableIntent, at: datetime) -> None:
                if (
                    current.command.tournament_id != Identifier(tournament_id)
                    or current.command.exchange_id.value not in exchanges
                ):
                    raise ValueError("production_cancellation_scope_invalid")

            def authorize_cancel(local_id: Identifier = saved.state.order_id) -> bool:
                current = store.latest(local_id)
                if current is None:
                    return False
                cancel_gate(current, utc_now())
                return True

            transport = TournamentCancellationTransport(
                credential, saved.state.venue_order_id, Identifier(tournament_id), authorize_cancel
            )
            dispatch_known_cancellation(
                store,
                saved.state.order_id,
                gate=cancel_gate,
                send=transport,
                clock=utc_now,
            )

    async def cleanup() -> bool:
        await asyncio.to_thread(
            check_canary_startup,
            reader,
            path,
            clock=utc_now,
            **({"allow_sales": True} if policy.cash.allow_sales else {}),
        )
        await asyncio.to_thread(cancel_open_orders, store.all(), utc_now())
        checked = await asyncio.to_thread(
            check_canary_startup,
            reader,
            path,
            clock=utc_now,
            **({"allow_sales": True} if policy.cash.allow_sales else {}),
        )
        return checked.linked_account_fresh and all(
            saved.state.status
            in (
                OrderStatus.FILLED,
                OrderStatus.CANCELLED,
                OrderStatus.REJECTED,
                OrderStatus.EXPIRED,
            )
            for saved in store.all()
        )

    reconciled = True
    try:
        result = await run_connected_canary(feed=feed, session=session, kill_switch=killed)
    finally:
        if submission_enabled:
            task = asyncio.create_task(cleanup())
            try:
                reconciled = await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
    return {
        "event": "production_session_completed",
        "reason": result.reason,
        "account_checks": result.account_checks,
        "evaluations": result.evaluations,
        "attempts": result.attempts,
        "shadow": result.shadow,
        "orders_reconciled": reconciled,
    }
