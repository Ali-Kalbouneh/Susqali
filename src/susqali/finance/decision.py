"""Deterministic pipeline from synchronized quotes to risk-screened proposals."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from enum import StrEnum
from hashlib import sha256

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.events import MarketDataQuote
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, MarketKey, Price, Quantity, Venue, fill_quantity, utc
from susqali.research.opportunities import ContractSide as OpportunitySide
from susqali.research.opportunities import OpportunityCandidate, OpportunityLeg, OpportunityType
from susqali.risk.engine import (
    OrderRiskRequest,
    RiskAction,
    RiskDecision,
    RiskLimits,
    RiskSnapshot,
    assess_order,
)
from susqali.risk.portfolio import (
    ContractSide as PortfolioSide,
)
from susqali.risk.portfolio import (
    GroupMembership,
    JointOutcome,
    PortfolioAction,
    PortfolioDecision,
    PortfolioLimits,
    PortfolioPosition,
    PortfolioSnapshot,
    assess_portfolio,
)
from susqali.strategy.timing import (
    DecisionEvidence,
    DecisionHistory,
    ExecutionStyle,
    MakerTakerInputs,
    ResearchOrderIntent,
    TimingDecision,
    TimingPolicy,
    TimingReason,
    choose_execution_style,
    evaluate_timing,
)
from susqali.valuation.edge import (
    ContractSide,
    EdgeConfig,
    EdgeEvaluation,
    SideEdge,
    UncertaintyConfig,
    UncertaintyEstimate,
    estimate_uncertainty,
    evaluate_executable_edges,
)
from susqali.valuation.reference import (
    ReferenceBlendConfig,
    ReferenceValuation,
    blend_reference_quotes,
)


class FinanceReason(StrEnum):
    READY = "risk_approved_research_intent"
    EXIT_READY = "risk_approved_position_exit"
    ACCOUNT_INVALID = "account_stale_unreconciled_or_inconsistent"
    AMBIGUOUS_MARKET = "ambiguous_market_identity"
    DISAGREEMENT = "reference_disagreement_over_limit"
    KELLY_LIMIT = "requested_size_exceeds_fractional_kelly"
    MAPPING_UNAPPROVED = "mapping_unapproved"
    REQUIRED_QUOTE_MISSING = "required_quote_missing_or_stale"
    REFERENCE_INCOMPLETE = "reference_sources_incomplete"
    VALUATION_UNCERTAIN = "valuation_uncertainty_over_limit"
    TARGET_UNAVAILABLE = "target_edge_unavailable"
    EDGE_BELOW_THRESHOLD = "net_edge_below_threshold"
    EXECUTION_POLICY_WAIT = "maker_taker_policy_wait"
    ORDER_RISK_REJECTED = "order_risk_rejected"
    PORTFOLIO_RISK_REJECTED = "portfolio_risk_rejected"
    TIMING_WAIT = "timing_gate_not_ready"


class FinanceDisposition(StrEnum):
    REJECT = "reject"
    WAIT = "wait"
    PROPOSE = "propose"


class FinancialAction(StrEnum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True, slots=True)
class FinancialDecisionRequest:
    observation_id: Identifier
    strategy_id: Identifier
    market: MarketKey
    state: CanonicalMarketState
    evaluated_at: datetime
    mapping_approved: bool
    mapping_penalty: Decimal
    requested_quantity: Quantity
    maximum_decision_uncertainty: Decimal
    maximum_maker_disagreement: Decimal
    execution_plan_ready: bool
    has_conflicting_order: bool
    reference_config: ReferenceBlendConfig
    uncertainty_config: UncertaintyConfig
    edge_config: EdgeConfig
    timing_policy: TimingPolicy
    decision_history: DecisionHistory
    risk_snapshot: RiskSnapshot
    risk_limits: RiskLimits
    portfolio_snapshot: PortfolioSnapshot
    portfolio_memberships: tuple[GroupMembership, ...]
    portfolio_limits: PortfolioLimits
    joint_outcomes: tuple[JointOutcome, ...]
    outcome_space_verified: bool
    account_as_of: datetime | None = None
    account_reconciled: bool = False
    maximum_account_age_ms: int = 5000
    kelly_fraction: Decimal = Decimal("0.25")
    maximum_reference_disagreement: Decimal = Decimal("0.1")
    allow_position_exits: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.observation_id, Identifier) or not isinstance(
            self.strategy_id, Identifier
        ):
            raise ValueError("Decision and strategy identifiers must be validated")
        if not isinstance(self.market, MarketKey) or not isinstance(
            self.state, CanonicalMarketState
        ):
            raise ValueError("Decision requires canonical market and normalized state")
        object.__setattr__(self, "evaluated_at", utc(self.evaluated_at))
        if type(self.mapping_approved) is not bool or type(self.outcome_space_verified) is not bool:
            raise ValueError("Mapping and scenario verification must be explicit booleans")
        if (
            type(self.execution_plan_ready) is not bool
            or type(self.has_conflicting_order) is not bool
        ):
            raise ValueError("Execution-plan and pending-order state must be explicit booleans")
        if not isinstance(self.requested_quantity, Quantity) or self.requested_quantity.units <= 0:
            raise ValueError("A positive canonical requested quantity is required")
        if any(
            not isinstance(value, Decimal)
            or not value.is_finite()
            or not Decimal(0) <= value <= Decimal(1)
            for value in (
                self.mapping_penalty,
                self.maximum_decision_uncertainty,
                self.maximum_maker_disagreement,
            )
        ):
            raise ValueError("Mapping and valuation thresholds must be Decimals in [0, 1]")
        if type(self.account_reconciled) is not bool:
            raise ValueError("Account reconciliation must be explicit")
        if type(self.allow_position_exits) is not bool:
            raise ValueError("Position exit policy must be explicit")
        if self.account_as_of is not None:
            object.__setattr__(self, "account_as_of", utc(self.account_as_of))
        if (
            type(self.maximum_account_age_ms) is not int
            or not 0 < self.maximum_account_age_ms <= 86400000
        ):
            raise ValueError("Account freshness must be positive and at most one day")
        if (
            not isinstance(self.kelly_fraction, Decimal)
            or not self.kelly_fraction.is_finite()
            or not 0 < self.kelly_fraction < 1
        ):
            raise ValueError("Fractional Kelly must be in (0, 1)")
        if (
            not isinstance(self.maximum_reference_disagreement, Decimal)
            or not self.maximum_reference_disagreement.is_finite()
            or not 0 <= self.maximum_reference_disagreement <= 1
        ):
            raise ValueError("Reference disagreement bound must be in [0, 1]")
        typed_fields = (
            (self.reference_config, ReferenceBlendConfig),
            (self.uncertainty_config, UncertaintyConfig),
            (self.edge_config, EdgeConfig),
            (self.timing_policy, TimingPolicy),
            (self.decision_history, DecisionHistory),
            (self.risk_snapshot, RiskSnapshot),
            (self.risk_limits, RiskLimits),
            (self.portfolio_snapshot, PortfolioSnapshot),
            (self.portfolio_limits, PortfolioLimits),
        )
        if any(not isinstance(value, expected) for value, expected in typed_fields):
            raise ValueError("Financial decision requires typed valuation, timing, and risk inputs")
        if not isinstance(self.portfolio_memberships, tuple) or not all(
            isinstance(item, GroupMembership) for item in self.portfolio_memberships
        ):
            raise ValueError("Portfolio memberships must be an immutable tuple of typed records")
        if not isinstance(self.joint_outcomes, tuple) or not all(
            isinstance(item, JointOutcome) for item in self.joint_outcomes
        ):
            raise ValueError("Joint outcomes must be an immutable tuple of typed records")


@dataclass(frozen=True, slots=True)
class FinancialResearchIntent:
    """Reviewable proposed buy. It has no venue method or submission authority."""

    timing_intent: ResearchOrderIntent
    side: ContractSide
    limit_price: Price
    quantity: Quantity
    execution_style: ExecutionStyle
    net_edge: Decimal
    risk_decision: RiskDecision
    portfolio_decision: PortfolioDecision
    opportunity: OpportunityCandidate
    action: FinancialAction = FinancialAction.BUY


@dataclass(frozen=True, slots=True)
class FinancialDecision:
    disposition: FinanceDisposition
    reason: FinanceReason
    history: DecisionHistory
    reference: ReferenceValuation | None = None
    uncertainty: UncertaintyEstimate | None = None
    edges: EdgeEvaluation | None = None
    risk_decision: RiskDecision | None = None
    portfolio_decision: PortfolioDecision | None = None
    timing_decision: TimingDecision | None = None
    intent: FinancialResearchIntent | None = None


@dataclass(frozen=True, slots=True)
class _Candidate:
    edge: SideEdge
    price: Price
    style: ExecutionStyle
    depth_ok: bool
    selected_net_edge: Decimal


def _fresh_market_quotes(request: FinancialDecisionRequest) -> tuple[MarketDataQuote, ...]:
    quotes = tuple(
        stream.quote
        for stream in request.state.streams
        if stream.synchronized and stream.market == request.market and stream.quote is not None
    )
    fresh: list[MarketDataQuote] = []
    for quote in quotes:
        assert quote is not None
        max_age = (
            request.edge_config.maximum_age_ms
            if quote.venue is Venue.SUSQ
            else request.reference_config.maximum_age_ms
        )
        try:
            if quote.is_fresh(request.evaluated_at, max_age):
                fresh.append(quote)
        except ValueError:
            continue
    return tuple(fresh)


def _price(value: Decimal) -> Price:
    result = Price.from_string(format(value, ".6f"))
    if result.decimal() != value:
        raise ValueError("Executable price cannot be represented exactly in canonical ticks")
    return result


def _reason(
    request: FinancialDecisionRequest,
    reason: FinanceReason,
    *,
    edge: Decimal = Decimal(0),
    data_healthy: bool = False,
    mapping_verified: bool = False,
    valuation_stable: bool = False,
    portfolio_acceptable: bool = False,
    depth_acceptable: bool = False,
    timing: TimingDecision | None = None,
) -> FinancialDecision:
    evidence = DecisionEvidence(
        request.observation_id,
        request.strategy_id,
        request.market,
        request.evaluated_at,
        edge,
        data_healthy,
        mapping_verified,
        valuation_stable,
        portfolio_acceptable,
        depth_acceptable,
        not request.has_conflicting_order,
        request.execution_plan_ready,
    )
    timing = timing or evaluate_timing(evidence, request.decision_history, request.timing_policy)
    disposition = (
        FinanceDisposition.WAIT
        if timing.reason in (TimingReason.PERSISTENCE, TimingReason.DEBOUNCE)
        else FinanceDisposition.REJECT
    )
    return FinancialDecision(disposition, reason, timing.history, timing_decision=timing)


def _position_exit(
    request: FinancialDecisionRequest,
    reference: ReferenceValuation,
    uncertainty: UncertaintyEstimate,
    target: MarketDataQuote,
) -> FinancialDecision | None:
    """Sell owned shares when executable proceeds exceed conservative hold value.

    This is a reduction of actual inventory, never an opposite-side purchase.
    Entry price does not determine whether holding still has positive value.
    Partial exits retain the full remaining risk basis until FIFO account proof
    establishes the actual released lots. Sale proceeds never fund another order
    before that proof. All market, timing, portfolio and kill gates still apply.
    """
    assert reference.fair_probability is not None
    choices = []
    for side in (ContractSide.YES, ContractSide.NO):
        owned = sum(
            (
                Decimal(p.quantity.units)
                for p in request.portfolio_snapshot.positions
                if p.market == request.market and p.side.value == side.value
            ),
            Decimal(0),
        )
        quantity = min(
            request.requested_quantity.units, int(owned.to_integral_value(rounding=ROUND_FLOOR))
        )
        price = (
            target.best_bid
            if side is ContractSide.YES
            else (target.best_ask.complement() if target.best_ask is not None else None)
        )
        depth = target.bid_size if side is ContractSide.YES else target.ask_size
        fair = (
            reference.fair_probability
            if side is ContractSide.YES
            else 1 - reference.fair_probability
        )
        net = (
            (
                price.decimal()
                - fair
                - request.edge_config.per_contract_cost
                - request.edge_config.uncertainty_aversion * uncertainty.value
            )
            if price
            else Decimal(0)
        )
        if (
            quantity > 0
            and price is not None
            and depth >= quantity
            and net > request.edge_config.minimum_edge
        ):
            choices.append((net, side, price, quantity))
    if not choices:
        return None
    net, side, price, quantity = max(choices, key=lambda c: (c[0], c[1] is ContractSide.YES))
    fee = request.edge_config.per_contract_cost * quantity
    if (
        request.risk_snapshot.free_balance < fee
        or price.cost(Quantity(quantity)) + fee > request.risk_limits.maximum_order_notional
    ):
        return _reason(request, FinanceReason.ORDER_RISK_REJECTED)
    remaining = Decimal(quantity)
    positions = []
    released = Decimal(0)
    owned_basis = Decimal(0)
    for position in request.portfolio_snapshot.positions:
        if position.market == request.market and position.side.value == side.value:
            owned_basis += position.cost
            amount = min(remaining, Decimal(position.quantity.units))
            remaining -= amount
            left = Decimal(position.quantity.units) - amount
            if left == 0:
                released += position.cost
            else:
                # No optimistic average-cost release before exact FIFO recovery.
                positions.append(
                    replace(
                        position,
                        quantity=fill_quantity(left),
                        additional_cost=position.cost - position.entry_price.decimal() * left,
                    )
                )
        else:
            positions.append(position)
    assert remaining == 0
    post = replace(
        request.portfolio_snapshot,
        positions=tuple(positions),
        equity=max(Decimal(0), request.portfolio_snapshot.equity - fee),
        session_loss=request.portfolio_snapshot.session_loss + fee,
    )
    markets = {p.market for p in positions}
    scenarios = tuple(
        replace(o, yes_markets=o.yes_markets & markets) for o in request.joint_outcomes
    )
    portfolio = assess_portfolio(
        post,
        request.portfolio_memberships,
        request.portfolio_limits,
        scenarios,
        outcome_space_verified=request.outcome_space_verified,
    )
    if portfolio.action is not PortfolioAction.APPROVE:
        return _reason(request, FinanceReason.PORTFOLIO_RISK_REJECTED)
    signal = f"sell:{side.value}:{quantity}"
    evidence = DecisionEvidence(
        request.observation_id,
        request.strategy_id,
        request.market,
        request.evaluated_at,
        net,
        True,
        True,
        True,
        True,
        True,
        not request.has_conflicting_order,
        request.execution_plan_ready,
        signal_key=signal,
    )
    timing = evaluate_timing(evidence, request.decision_history, request.timing_policy)
    if timing.reason is not TimingReason.READY or timing.intent is None:
        return FinancialDecision(
            FinanceDisposition.WAIT,
            FinanceReason.TIMING_WAIT,
            timing.history,
            reference=reference,
            uncertainty=uncertainty,
            portfolio_decision=portfolio,
            timing_decision=timing,
        )
    identity = Identifier(
        "exit:"
        + sha256(
            (signal + request.observation_id.value + request.evaluated_at.isoformat()).encode()
        ).hexdigest()
    )
    before = sum(
        (
            x.worst_case_loss
            for x in request.risk_snapshot.contract_exposures
            if x.market == request.market
        ),
        Decimal(0),
    )
    proceeds = price.cost(Quantity(quantity))
    risk = RiskDecision(
        identity,
        RiskAction.APPROVE,
        (),
        max(Decimal(0), owned_basis - proceeds) + fee,
        before,
        max(Decimal(0), before - released) + fee,
        request.risk_snapshot.free_balance,
        request.risk_snapshot.free_balance - fee,
    )
    snapshots = tuple(
        s.quote.event_id
        for s in request.state.streams
        if s.market == request.market and s.quote is not None
    )
    opportunity = OpportunityCandidate(
        identity,
        "reference-value-position-exit",
        "1",
        OpportunityType.RELATIVE_VALUE,
        (
            OpportunityLeg(
                request.market,
                Venue.SUSQ,
                target.venue_market_id,
                OpportunitySide(side.value),
                price.decimal(),
                Decimal(quantity),
            ),
        ),
        net,
        (("held_side_wins", proceeds - quantity - fee), ("held_side_loses", proceeds - fee)),
        Decimal("0.5"),
        Decimal("0.5"),
        Decimal(quantity),
        0,
        "Any quote, holding, account or risk input changes",
        ("Fully backed SELL only; no shorting or complementary BUY",),
        snapshots,
        "research",
        request.evaluated_at,
    )
    intent = FinancialResearchIntent(
        timing.intent,
        side,
        price,
        Quantity(quantity),
        ExecutionStyle.TAKER,
        net,
        risk,
        portfolio,
        opportunity,
        FinancialAction.SELL,
    )
    return FinancialDecision(
        FinanceDisposition.PROPOSE,
        FinanceReason.EXIT_READY,
        timing.history,
        reference=reference,
        uncertainty=uncertainty,
        risk_decision=risk,
        portfolio_decision=portfolio,
        timing_decision=timing,
        intent=intent,
    )


@decimal_calculation
def evaluate_financial_decision(request: FinancialDecisionRequest) -> FinancialDecision:
    """Reproducible path from normalized quotes to a risk-approved research proposal."""
    if not isinstance(request, FinancialDecisionRequest):
        raise ValueError("Expected typed financial decision request")
    if (
        not request.account_reconciled
        or request.account_as_of is None
        or not (
            timedelta(0)
            <= request.evaluated_at - request.account_as_of
            <= timedelta(milliseconds=request.maximum_account_age_ms)
        )
    ):
        return _reason(request, FinanceReason.ACCOUNT_INVALID)
    costs: dict[MarketKey, Decimal] = {}
    for position in request.portfolio_snapshot.positions:
        costs[position.market] = costs.get(position.market, Decimal(0)) + position.cost
    exposures = {
        item.market: item.worst_case_loss for item in request.risk_snapshot.contract_exposures
    }
    if request.risk_snapshot.free_balance > request.portfolio_snapshot.equity or any(
        exposures.get(market, Decimal(0)) < cost for market, cost in costs.items()
    ):
        return _reason(request, FinanceReason.ACCOUNT_INVALID)
    if not request.mapping_approved:
        return _reason(request, FinanceReason.MAPPING_UNAPPROVED, mapping_verified=False)

    for venue in (Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ):
        if (
            sum(
                stream.market == request.market and stream.key.venue is venue
                for stream in request.state.streams
            )
            > 1
        ):
            return _reason(request, FinanceReason.AMBIGUOUS_MARKET)
    quotes = _fresh_market_quotes(request)
    by_venue = {quote.venue: quote for quote in quotes}
    required = (Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ)
    if any(venue not in by_venue for venue in required):
        return _reason(request, FinanceReason.REQUIRED_QUOTE_MISSING)
    reference_quotes = (by_venue[Venue.KALSHI], by_venue[Venue.POLYMARKET])
    reference = blend_reference_quotes(
        reference_quotes, now=request.evaluated_at, config=request.reference_config
    )
    if reference.fair_probability is None or any(
        item.exclusion is not None for item in reference.estimates
    ):
        blocked = _reason(
            request,
            FinanceReason.REFERENCE_INCOMPLETE,
            data_healthy=True,
            mapping_verified=True,
        )
        return FinancialDecision(
            blocked.disposition,
            blocked.reason,
            blocked.history,
            reference=reference,
            timing_decision=blocked.timing_decision,
        )
    uncertainty = estimate_uncertainty(
        reference,
        now=request.evaluated_at,
        mapping_penalty=request.mapping_penalty,
        config=request.uncertainty_config,
    )
    if uncertainty.source_disagreement > request.maximum_reference_disagreement:
        return _reason(request, FinanceReason.DISAGREEMENT)
    valuation_stable = uncertainty.value <= request.maximum_decision_uncertainty
    edges = evaluate_executable_edges(
        reference,
        by_venue[Venue.SUSQ],
        uncertainty,
        now=request.evaluated_at,
        config=request.edge_config,
        mapping_approved=True,
    )
    if not valuation_stable:
        blocked = _reason(
            request,
            FinanceReason.VALUATION_UNCERTAIN,
            data_healthy=True,
            mapping_verified=True,
            valuation_stable=False,
        )
        return FinancialDecision(
            blocked.disposition,
            blocked.reason,
            blocked.history,
            reference,
            uncertainty,
            edges,
            timing_decision=blocked.timing_decision,
        )

    if request.allow_position_exits:
        exit_decision = _position_exit(request, reference, uncertainty, by_venue[Venue.SUSQ])
        if exit_decision is not None:
            return exit_decision

    candidates: list[_Candidate] = []
    edge_sides = tuple(side for side in (edges.yes, edges.no) if side is not None)
    target = by_venue[Venue.SUSQ]
    for side_edge in (edges.yes, edges.no):
        if side_edge is None:
            continue
        is_yes = side_edge.side is ContractSide.YES
        if is_yes:
            taker_price = target.best_ask
            maker_decimal_price = target.best_bid.decimal() if target.best_bid is not None else None
            visible_taker_depth = target.ask_size
            visible_maker_depth = target.bid_size
        else:
            taker_price = _price(side_edge.executable_price)
            maker_decimal_price = (
                Decimal(1) - target.best_ask.decimal() if target.best_ask is not None else None
            )
            visible_taker_depth = target.bid_size
            visible_maker_depth = target.ask_size
        maker_edge = (
            side_edge.fair_probability
            - maker_decimal_price
            - side_edge.execution_cost
            - side_edge.uncertainty_charge
            if maker_decimal_price is not None
            else Decimal(0)
        )
        stable_for_maker = maker_decimal_price is not None and (
            uncertainty.source_disagreement <= request.maximum_maker_disagreement
        )
        style = choose_execution_style(
            MakerTakerInputs(
                side_edge.net_edge.quantize(Decimal("1E-18"), rounding=ROUND_FLOOR),
                maker_edge.quantize(Decimal("1E-18"), rounding=ROUND_FLOOR),
                request.edge_config.minimum_edge,
                visible_taker_depth,
                Decimal(request.requested_quantity.units),
                stable_for_maker,
            )
        )
        depth_ok = (
            visible_taker_depth >= Decimal(request.requested_quantity.units)
            if style is ExecutionStyle.TAKER
            else visible_maker_depth >= Decimal(request.requested_quantity.units)
        )
        if style is ExecutionStyle.TAKER and taker_price is not None:
            candidates.append(
                _Candidate(side_edge, taker_price, style, depth_ok, side_edge.net_edge)
            )
        elif style is ExecutionStyle.MAKER and maker_decimal_price is not None and depth_ok:
            candidates.append(
                _Candidate(side_edge, _price(maker_decimal_price), style, depth_ok, maker_edge)
            )

    eligible = [
        candidate
        for candidate in candidates
        if candidate.selected_net_edge > request.edge_config.minimum_edge
    ]
    if not eligible:
        best = max(candidates, key=lambda item: item.selected_net_edge, default=None)
        reason = (
            FinanceReason.EXECUTION_POLICY_WAIT
            if edge_sides
            else FinanceReason.EDGE_BELOW_THRESHOLD
        )
        blocked = _reason(
            request,
            reason,
            edge=best.selected_net_edge if best else Decimal(0),
            data_healthy=True,
            mapping_verified=True,
            valuation_stable=True,
            depth_acceptable=bool(candidates),
        )
        return FinancialDecision(
            blocked.disposition,
            blocked.reason,
            blocked.history,
            reference,
            uncertainty,
            edges,
            timing_decision=blocked.timing_decision,
        )

    eligible = [
        replace(
            item,
            selected_net_edge=item.selected_net_edge.quantize(
                Decimal("1E-18"), rounding=ROUND_FLOOR
            ),
        )
        for item in eligible
    ]
    # Highest conservative edge wins; YES is the stable tie-breaker.
    candidate = max(
        eligible,
        key=lambda item: (item.selected_net_edge, item.edge.side is ContractSide.YES),
    )
    # Use the uncertainty-adjusted edge and an all-in cost for conservative sizing.
    unit_cost = candidate.price.decimal() + candidate.edge.execution_cost
    if not 0 < unit_cost < 1:
        return _reason(request, FinanceReason.KELLY_LIMIT)
    kelly_budget = (
        request.portfolio_snapshot.equity
        * request.kelly_fraction
        * max(Decimal(0), candidate.selected_net_edge)
        / (1 - unit_cost)
    )
    remaining_kelly_budget = max(
        Decimal(0), kelly_budget - exposures.get(request.market, Decimal(0))
    )
    kelly_quantity = int(
        (remaining_kelly_budget / unit_cost).to_integral_value(rounding=ROUND_FLOOR)
    )
    if request.requested_quantity.units > kelly_quantity:
        return _reason(request, FinanceReason.KELLY_LIMIT)
    signal_key = (
        f"{candidate.edge.side.value}:{candidate.style.value}:{request.requested_quantity.units}"
    )
    identity = "|".join(
        (
            request.observation_id.value,
            request.strategy_id.value,
            request.market.stable_key(),
            signal_key,
            str(candidate.price.ticks),
            str(candidate.selected_net_edge),
            str(unit_cost),
            request.evaluated_at.isoformat(),
            *(repr(by_venue[v]) for v in required),
            *(by_venue[v].event_id.value for v in required),
        )
    )
    request_id = Identifier(f"finance:{sha256(identity.encode()).hexdigest()}")
    extra_cost = (candidate.edge.execution_cost * request.requested_quantity.units).quantize(
        Decimal("1E-18"), rounding=ROUND_CEILING
    )
    opportunity = OpportunityCandidate(
        opportunity_id=request_id,
        detector_name="reference-value-pipeline",
        detector_version="2",
        opportunity_type=OpportunityType.RELATIVE_VALUE,
        required_legs=(
            OpportunityLeg(
                request.market,
                Venue.SUSQ,
                target.venue_market_id,
                OpportunitySide(candidate.edge.side.value),
                candidate.price.decimal(),
                Decimal(request.requested_quantity.units),
            ),
        ),
        expected_edge=candidate.selected_net_edge,
        payoff_by_scenario=(
            ("chosen_side_wins", (1 - unit_cost).quantize(Decimal("1E-18"), rounding=ROUND_FLOOR)),
            ("chosen_side_loses", (-unit_cost).quantize(Decimal("1E-18"), rounding=ROUND_FLOOR)),
        ),
        confidence=Decimal("0.5"),
        estimated_fill_probability=Decimal("0.5"),
        estimated_capacity=Decimal(request.requested_quantity.units),
        holding_horizon_seconds=0,
        invalidation_condition="Any quote, mapping, account or risk input changes",
        execution_assumptions=(
            "Research-only; no execution authority",
            "All execution allowances reserved conservatively",
        ),
        evidence_snapshot_ids=tuple(by_venue[venue].event_id for venue in required),
        status="research",
        created_at=request.evaluated_at,
    )
    order = OrderRiskRequest(
        request_id, request.market, candidate.price, request.requested_quantity, extra_cost
    )
    risk = assess_order(order, request.risk_snapshot, request.risk_limits)
    if risk.action is not RiskAction.APPROVE:
        decision = _reason(
            request,
            FinanceReason.ORDER_RISK_REJECTED,
            edge=candidate.selected_net_edge,
            data_healthy=True,
            mapping_verified=True,
            valuation_stable=True,
            depth_acceptable=candidate.depth_ok,
        )
        return FinancialDecision(
            FinanceDisposition.REJECT,
            FinanceReason.ORDER_RISK_REJECTED,
            decision.history,
            reference,
            uncertainty,
            edges,
            risk,
            timing_decision=decision.timing_decision,
        )

    portfolio_position = PortfolioPosition(
        request.market,
        PortfolioSide(candidate.edge.side.value),
        candidate.price,
        request.requested_quantity,
        extra_cost,
    )
    portfolio = assess_portfolio(
        request.portfolio_snapshot,
        request.portfolio_memberships,
        request.portfolio_limits,
        request.joint_outcomes,
        outcome_space_verified=request.outcome_space_verified,
        proposed_position=portfolio_position,
    )
    if portfolio.action is not PortfolioAction.APPROVE:
        decision = _reason(
            request,
            FinanceReason.PORTFOLIO_RISK_REJECTED,
            edge=candidate.selected_net_edge,
            data_healthy=True,
            mapping_verified=True,
            valuation_stable=True,
            portfolio_acceptable=False,
            depth_acceptable=candidate.depth_ok,
        )
        return FinancialDecision(
            FinanceDisposition.REJECT,
            FinanceReason.PORTFOLIO_RISK_REJECTED,
            decision.history,
            reference,
            uncertainty,
            edges,
            risk,
            portfolio,
            decision.timing_decision,
        )

    evidence = DecisionEvidence(
        request.observation_id,
        request.strategy_id,
        request.market,
        request.evaluated_at,
        candidate.selected_net_edge,
        True,
        True,
        True,
        True,
        candidate.depth_ok,
        not request.has_conflicting_order,
        request.execution_plan_ready,
        signal_key=signal_key,
    )
    timing = evaluate_timing(evidence, request.decision_history, request.timing_policy)
    if timing.reason is not TimingReason.READY or timing.intent is None:
        return FinancialDecision(
            FinanceDisposition.WAIT,
            FinanceReason.TIMING_WAIT,
            timing.history,
            reference,
            uncertainty,
            edges,
            risk,
            portfolio,
            timing,
        )
    intent = FinancialResearchIntent(
        timing.intent,
        candidate.edge.side,
        candidate.price,
        request.requested_quantity,
        candidate.style,
        candidate.selected_net_edge,
        risk,
        portfolio,
        opportunity,
    )
    return FinancialDecision(
        FinanceDisposition.PROPOSE,
        FinanceReason.READY,
        timing.history,
        reference,
        uncertainty,
        edges,
        risk,
        portfolio,
        timing,
        intent,
    )
