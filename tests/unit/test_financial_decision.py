from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from susqali.domain.events import MarketDataQuote, SourceStatus
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, MarketKey, Office, Party, Price, Quantity, Venue
from susqali.finance.decision import (
    FinanceDisposition,
    FinanceReason,
    FinancialDecisionRequest,
    _price,
    evaluate_financial_decision,
)
from susqali.risk.engine import MarketExposure, RiskLimits, RiskSnapshot
from susqali.risk.portfolio import (
    ContractSide as PortfolioSide,
)
from susqali.risk.portfolio import (
    JointOutcome,
    PortfolioAction,
    PortfolioLimits,
    PortfolioPosition,
    PortfolioSnapshot,
)
from susqali.strategy.timing import DecisionHistory, ExecutionStyle, TimingPolicy, TimingReason
from susqali.valuation.edge import EdgeConfig, UncertaintyConfig
from susqali.valuation.reference import ReferenceBlendConfig

NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
REFERENCE_CONFIG = ReferenceBlendConfig(
    5_000,
    2_500,
    Decimal("0.0001"),
    ((Venue.KALSHI, Decimal(1)), (Venue.POLYMARKET, Decimal(1))),
    50,
)
UNCERTAINTY_CONFIG = UncertaintyConfig(
    5_000, Decimal("0.01"), Decimal(1), Decimal(1), Decimal(1), Decimal("0.5"), 50
)
EDGE_CONFIG = EdgeConfig(5_000, Decimal("0.01"), Decimal(0), Decimal("0.02"), 50)
TIMING_POLICY = TimingPolicy(Decimal("0.02"), 1, 0, 0)


def quote(venue: Venue, midpoint: str, half_spread: str, *, age_ms: int = 0) -> MarketDataQuote:
    observed = NOW.replace(microsecond=NOW.microsecond)  # fixed event time for replay
    if age_ms:
        from datetime import timedelta

        observed -= timedelta(milliseconds=age_ms)
    mid = Decimal(midpoint)
    half = Decimal(half_spread)
    return MarketDataQuote(
        Identifier(f"{venue.value}:event"),
        MARKET,
        venue,
        Identifier(f"{venue.value}:market"),
        Price.from_string(format(mid - half, ".6f")),
        Price.from_string(format(mid + half, ".6f")),
        Decimal(100),
        Decimal(100),
        observed,
        observed,
        SourceStatus.HEALTHY,
        1,
    )


def request(
    *,
    probability: str = "0.70",
    susq_mid: str = "0.45",
    risk_limits: RiskLimits | None = None,
    portfolio_limits: PortfolioLimits | None = None,
    mapping_approved: bool = True,
    outcome_space_verified: bool = True,
    history: DecisionHistory | None = None,
) -> FinancialDecisionRequest:
    state = CanonicalMarketState()
    for venue in (Venue.KALSHI, Venue.POLYMARKET):
        state = state.accept_snapshot(quote(venue, probability, "0.01"))
    state = state.accept_snapshot(quote(Venue.SUSQ, susq_mid, "0.05"))
    return FinancialDecisionRequest(
        Identifier("obs:financial-1"),
        Identifier("strategy:reference-value"),
        MARKET,
        state,
        NOW,
        mapping_approved,
        Decimal("0.01"),
        Quantity(10),
        Decimal("0.5"),
        Decimal("0.1"),
        True,
        False,
        REFERENCE_CONFIG,
        UNCERTAINTY_CONFIG,
        EDGE_CONFIG,
        TIMING_POLICY,
        history or DecisionHistory(),
        RiskSnapshot(Decimal(100_000)),
        risk_limits or RiskLimits(Decimal(1_000), Decimal(1_000), Decimal(0)),
        PortfolioSnapshot((), Decimal(100_000), Decimal(100_000), Decimal(0)),
        (),
        portfolio_limits
        or PortfolioLimits(Decimal(10_000), Decimal(10_000), Decimal(10_000), Decimal(10_000)),
        (
            JointOutcome(Identifier("scenario:no"), frozenset()),
            JointOutcome(Identifier("scenario:yes"), frozenset({MARKET})),
        ),
        outcome_space_verified,
        account_as_of=NOW,
        account_reconciled=True,
    )


def test_normalized_quotes_produce_deterministic_risk_approved_non_submitting_intent() -> None:
    inputs = request()
    first = evaluate_financial_decision(inputs)
    second = evaluate_financial_decision(inputs)
    assert first == second
    assert first.disposition is FinanceDisposition.PROPOSE
    assert first.reason is FinanceReason.READY
    assert first.reference is not None and first.reference.fair_probability is not None
    assert first.uncertainty is not None
    assert first.risk_decision is not None
    assert first.portfolio_decision is not None
    assert first.portfolio_decision.action is PortfolioAction.APPROVE
    assert first.intent is not None
    assert first.intent.side.value == "yes"
    assert first.intent.execution_style is ExecutionStyle.TAKER
    assert first.intent.limit_price == Price.from_string("0.500000")
    assert first.intent.quantity == Quantity(10)
    assert first.intent.timing_intent.submission_authorized is False


def test_mapping_and_missing_or_stale_data_fail_closed_and_reset_timing() -> None:
    result = evaluate_financial_decision(request(mapping_approved=False))
    assert result.disposition is FinanceDisposition.REJECT
    assert result.reason is FinanceReason.MAPPING_UNAPPROVED
    assert result.history.evidence == ()

    missing_state = CanonicalMarketState().accept_snapshot(quote(Venue.KALSHI, "0.7", "0.01"))
    partial = replace(request(), state=missing_state)
    result = evaluate_financial_decision(partial)
    assert result.reason is FinanceReason.REQUIRED_QUOTE_MISSING

    stale_state = CanonicalMarketState()
    for venue in (Venue.KALSHI, Venue.POLYMARKET):
        stale_state = stale_state.accept_snapshot(quote(venue, "0.7", "0.01", age_ms=6_000))
    stale_state = stale_state.accept_snapshot(quote(Venue.SUSQ, "0.45", "0.05"))
    result = evaluate_financial_decision(replace(request(), state=stale_state))
    assert result.reason is FinanceReason.REQUIRED_QUOTE_MISSING


def test_order_and_joint_portfolio_risk_rejections_are_explained() -> None:
    order_limited = request(risk_limits=RiskLimits(Decimal(1), Decimal(1), Decimal(0)))
    result = evaluate_financial_decision(order_limited)
    assert result.disposition is FinanceDisposition.REJECT
    assert result.reason is FinanceReason.ORDER_RISK_REJECTED
    assert result.risk_decision is not None
    assert result.portfolio_decision is None

    portfolio_limited = request(
        portfolio_limits=PortfolioLimits(
            Decimal(10_000), Decimal(10_000), Decimal(10_000), Decimal(3)
        )
    )
    result = evaluate_financial_decision(portfolio_limited)
    assert result.disposition is FinanceDisposition.REJECT
    assert result.reason is FinanceReason.PORTFOLIO_RISK_REJECTED
    assert result.portfolio_decision is not None
    assert result.portfolio_decision.worst_case_loss == Decimal("5.1")


def test_scenario_coverage_and_pending_orders_block_proposals() -> None:
    no_scenario_proof = evaluate_financial_decision(request(outcome_space_verified=False))
    assert no_scenario_proof.reason is FinanceReason.PORTFOLIO_RISK_REJECTED

    pending = replace(request(), has_conflicting_order=True)
    blocked = evaluate_financial_decision(pending)
    assert blocked.disposition is FinanceDisposition.WAIT
    assert blocked.reason is FinanceReason.TIMING_WAIT
    assert blocked.timing_decision is not None
    assert blocked.timing_decision.reason is TimingReason.PREREQUISITE_MISSING


def test_no_side_is_selected_when_reference_price_is_lower_than_susq_yes_price() -> None:
    result = evaluate_financial_decision(request(probability="0.20", susq_mid="0.65"))
    assert result.disposition is FinanceDisposition.PROPOSE
    assert result.intent is not None
    assert result.intent.side.value == "no"
    assert result.intent.limit_price == Price.from_string("0.400000")


def test_timing_history_defers_first_proposal_then_emits_on_second_observation() -> None:
    first_request = request()
    first_result = evaluate_financial_decision(
        replace(first_request, timing_policy=TimingPolicy(Decimal("0.02"), 2, 0, 0))
    )
    assert first_result.disposition is FinanceDisposition.WAIT
    assert first_result.history.evidence
    second_request = replace(
        first_request,
        observation_id=Identifier("obs:financial-2"),
        evaluated_at=NOW.replace(second=NOW.second + 1),
        timing_policy=TimingPolicy(Decimal("0.02"), 2, 0, 0),
        decision_history=first_result.history,
    )
    second = evaluate_financial_decision(second_request)
    assert second.disposition is FinanceDisposition.PROPOSE


def test_invalid_financial_request_is_rejected_at_typed_boundary() -> None:
    with pytest.raises(ValueError, match="explicit booleans"):
        replace(request(), mapping_approved=1)  # type: ignore[arg-type]


def test_reference_incomplete_and_uncertainty_over_limit_reset_history() -> None:
    inputs = request()
    state = inputs.state
    poly = next(stream.quote for stream in state.streams if stream.key.venue is Venue.POLYMARKET)
    assert poly is not None
    state = state.accept_snapshot(replace(poly, bid_size=Decimal(0)))
    incomplete = evaluate_financial_decision(replace(inputs, state=state))
    assert incomplete.reason is FinanceReason.REFERENCE_INCOMPLETE
    assert incomplete.history.evidence == ()

    uncertain = evaluate_financial_decision(
        replace(inputs, maximum_decision_uncertainty=Decimal("0.01"))
    )
    assert uncertain.reason is FinanceReason.VALUATION_UNCERTAIN
    assert uncertain.uncertainty is not None
    assert uncertain.uncertainty.value > Decimal("0.01")


def test_maker_intent_uses_passive_price_and_maker_edge_when_taker_edge_is_thin() -> None:
    result = evaluate_financial_decision(request(probability="0.52"))
    assert result.disposition is FinanceDisposition.PROPOSE
    assert result.intent is not None
    assert result.intent.execution_style is ExecutionStyle.MAKER
    assert result.intent.limit_price == Price.from_string("0.400000")
    assert result.intent.net_edge == Decimal("0.11")


def test_depth_shortfall_and_no_executable_side_do_not_emit_intents() -> None:
    inputs = request()
    target = next(stream.quote for stream in inputs.state.streams if stream.key.venue is Venue.SUSQ)
    assert target is not None
    shallow = replace(target, ask_size=Decimal("0.5"), bid_size=Decimal("0.5"))
    state = inputs.state.accept_snapshot(shallow)
    shortfall = evaluate_financial_decision(replace(inputs, state=state))
    assert shortfall.disposition is FinanceDisposition.REJECT
    assert shortfall.reason is FinanceReason.EXECUTION_POLICY_WAIT
    assert shortfall.intent is None

    empty_target = replace(
        target, best_bid=None, bid_size=Decimal(0), best_ask=None, ask_size=Decimal(0)
    )
    state = inputs.state.accept_snapshot(empty_target)
    unavailable = evaluate_financial_decision(replace(inputs, state=state))
    assert unavailable.reason is FinanceReason.EDGE_BELOW_THRESHOLD


def test_unrepresentable_internal_price_is_rejected_not_rounded() -> None:
    with pytest.raises(ValueError, match="represented exactly"):
        _price(Decimal("0.1234567"))


def test_group_coverage_failure_blocks_financial_proposal() -> None:
    from susqali.risk.portfolio import GroupKind, GroupMembership

    base = request()
    grouped = replace(
        base,
        portfolio_memberships=(GroupMembership(MARKET, GroupKind.RACE, Identifier("race:al")),),
        portfolio_limits=PortfolioLimits(
            Decimal(10_000),
            Decimal(10_000),
            Decimal(10_000),
            Decimal(10_000),
            (),
        ),
    )
    result = evaluate_financial_decision(grouped)
    assert result.reason is FinanceReason.PORTFOLIO_RISK_REJECTED
    assert result.portfolio_decision is not None
    assert PortfolioAction.REJECT is result.portfolio_decision.action


def test_joint_scenarios_include_existing_hedge_without_double_counting_losses() -> None:
    base = request()
    existing_no = PortfolioPosition(
        MARKET, PortfolioSide.NO, Price.from_string("0.400000"), Quantity(10)
    )
    inputs = replace(
        base,
        risk_snapshot=RiskSnapshot(
            Decimal(100_000), (MarketExposure(MARKET, Decimal("4.000000")),)
        ),
        portfolio_snapshot=PortfolioSnapshot(
            (existing_no,), Decimal(100_000), Decimal(100_000), Decimal(0)
        ),
    )
    result = evaluate_financial_decision(inputs)
    assert result.disposition is FinanceDisposition.PROPOSE
    assert result.intent is not None and result.intent.side.value == "yes"
    assert result.risk_decision is not None
    assert result.risk_decision.contract_exposure_after == Decimal("9.100000")
    assert result.portfolio_decision is not None
    # The existing NO and proposed YES each cost 4 and 5, but together pay 10
    # under either complete binary outcome, yielding no scenario downside.
    assert tuple(item.loss for item in result.portfolio_decision.scenario_losses) == (
        Decimal(0),
        Decimal(0),
    )
    assert result.portfolio_decision.worst_case_loss == Decimal(0)


def test_request_validation_rejects_untyped_incomplete_inputs() -> None:
    base = request()
    for changes, message in (
        ({"observation_id": "bad"}, "identifiers"),
        ({"market": "bad"}, "canonical market"),
        ({"state": None}, "canonical market"),
        ({"execution_plan_ready": 1}, "explicit booleans"),
        ({"requested_quantity": Quantity(0)}, "positive canonical"),
        ({"mapping_penalty": Decimal("NaN")}, r"Decimals in \[0, 1\]"),
        ({"edge_config": None}, "typed valuation"),
        ({"portfolio_memberships": ["bad"]}, "immutable tuple"),
        ({"joint_outcomes": ["bad"]}, "immutable tuple"),
    ):
        with pytest.raises(ValueError, match=message):
            replace(base, **changes)
    with pytest.raises(ValueError, match="Expected typed financial"):
        evaluate_financial_decision(None)  # type: ignore[arg-type]


def test_freshness_exception_is_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        MarketDataQuote,
        "is_fresh",
        lambda self, now, maximum_age_ms: (_ for _ in ()).throw(ValueError("bad clock")),
    )
    result = evaluate_financial_decision(request())
    assert result.reason is FinanceReason.REQUIRED_QUOTE_MISSING
    assert result.intent is None


def test_spec_account_freshness_reconciliation_and_consistency_fail_closed() -> None:
    from datetime import timedelta

    base = request()
    cases = (
        replace(base, account_reconciled=False),
        replace(base, account_as_of=None),
        replace(base, account_as_of=NOW - timedelta(seconds=6)),
        replace(base, account_as_of=NOW + timedelta(seconds=1)),
        replace(
            base,
            portfolio_snapshot=PortfolioSnapshot(
                (
                    PortfolioPosition(
                        MARKET, PortfolioSide.YES, Price.from_string("0.5"), Quantity(1)
                    ),
                ),
                Decimal(100000),
                Decimal(100000),
                Decimal(0),
            ),
        ),
    )
    for inputs in cases:
        result = evaluate_financial_decision(inputs)
        assert result.reason is FinanceReason.ACCOUNT_INVALID
        assert result.intent is None


def test_spec_ambiguous_venue_identity_never_selects_last_quote() -> None:
    base = request()
    duplicate = replace(quote(Venue.SUSQ, "0.45", "0.05"), venue_market_id=Identifier("susq:other"))
    result = evaluate_financial_decision(replace(base, state=base.state.accept_snapshot(duplicate)))
    assert result.reason is FinanceReason.AMBIGUOUS_MARKET
    assert result.intent is None


def test_spec_costs_consume_cash_contract_and_scenario_budgets() -> None:
    base = request()
    for inputs in (
        replace(base, risk_snapshot=RiskSnapshot(Decimal(5))),
        replace(base, risk_limits=RiskLimits(Decimal(5), Decimal(100), Decimal(0))),
        replace(
            base,
            portfolio_limits=PortfolioLimits(Decimal(100), Decimal(100), Decimal(100), Decimal(5)),
        ),
    ):
        result = evaluate_financial_decision(inputs)
        assert result.disposition is FinanceDisposition.REJECT
        assert result.intent is None
    allowed = evaluate_financial_decision(base)
    assert allowed.intent is not None
    assert allowed.intent.opportunity.status == "research"
    assert len(allowed.intent.opportunity.evidence_snapshot_ids) == 3
    assert allowed.risk_decision is not None
    assert allowed.risk_decision.order_worst_case_loss == Decimal("5.10")


def test_spec_fractional_kelly_caps_total_contract_stake() -> None:
    base = replace(
        request(),
        risk_snapshot=RiskSnapshot(Decimal(100)),
        portfolio_snapshot=PortfolioSnapshot((), Decimal(100), Decimal(100), Decimal(0)),
    )
    # gamma=.25, p=.7, all-in q=.51 => stake=100*.25*.19/.49;
    # floor(stake/.51)=19 shares. Twenty shares exceed fractional Kelly.
    assert (
        evaluate_financial_decision(replace(base, requested_quantity=Quantity(19))).intent
        is not None
    )
    assert (
        evaluate_financial_decision(replace(base, requested_quantity=Quantity(20))).reason
        is FinanceReason.KELLY_LIMIT
    )
    allocated = replace(
        base,
        risk_snapshot=RiskSnapshot(Decimal(100), (MarketExposure(MARKET, Decimal(10)),)),
        requested_quantity=Quantity(1),
    )
    assert evaluate_financial_decision(allocated).reason is FinanceReason.KELLY_LIMIT


def test_spec_opposite_side_cannot_inherit_persistence() -> None:
    from datetime import timedelta

    policy = TimingPolicy(Decimal("0.02"), 2, 0, 0)
    first = evaluate_financial_decision(replace(request(), timing_policy=policy))
    second = evaluate_financial_decision(
        replace(
            request(probability="0.20", susq_mid="0.65"),
            observation_id=Identifier("obs:opposite"),
            evaluated_at=NOW + timedelta(seconds=1),
            timing_policy=policy,
            decision_history=first.history,
        )
    )
    assert second.disposition is FinanceDisposition.WAIT
    assert second.intent is None
    assert len(second.history.evidence) == 1


def test_spec_reference_disagreement_blocks_taker_as_well_as_maker() -> None:
    base = request()
    state = base.state.accept_snapshot(quote(Venue.POLYMARKET, "0.90", "0.01"))
    result = evaluate_financial_decision(replace(base, state=state))
    assert result.reason is FinanceReason.DISAGREEMENT
    assert result.intent is None


def test_pipeline_handles_nonterminating_reference_and_hostile_decimal_context() -> None:
    from decimal import Inexact, localcontext

    base = request()
    state = base.state.accept_snapshot(quote(Venue.POLYMARKET, "0.713", "0.007"))
    base = replace(base, state=state)
    expected = evaluate_financial_decision(base)
    assert expected.intent is not None
    with localcontext() as context:
        context.prec = 2
        context.Emax = 2
        context.Emin = -2
        context.traps[Inexact] = True
        assert evaluate_financial_decision(base) == expected


def test_side_change_preserves_market_strategy_debounce() -> None:
    from datetime import timedelta

    policy = TimingPolicy(Decimal("0.02"), 1, 0, 10)
    first = evaluate_financial_decision(replace(request(), timing_policy=policy))
    assert first.intent is not None
    second = evaluate_financial_decision(
        replace(
            request(probability="0.20", susq_mid="0.65"),
            observation_id=Identifier("obs:flip"),
            evaluated_at=NOW + timedelta(seconds=1),
            timing_policy=policy,
            decision_history=first.history,
        )
    )
    assert second.intent is None
    assert second.timing_decision is not None
    assert second.timing_decision.reason is TimingReason.DEBOUNCE


def test_opportunity_identity_changes_when_cost_model_changes() -> None:
    first = evaluate_financial_decision(request())
    changed = evaluate_financial_decision(
        replace(request(), edge_config=replace(EDGE_CONFIG, per_contract_cost=Decimal("0.02")))
    )
    assert first.intent is not None and changed.intent is not None
    assert first.intent.opportunity.opportunity_id != changed.intent.opportunity.opportunity_id
