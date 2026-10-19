import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from susqali.domain.values import Price, Quantity, fill_quantity
from susqali.finance.decision import (
    FinanceDisposition,
    FinanceReason,
    FinancialAction,
    FinancialDecisionRequest,
    evaluate_financial_decision,
)
from susqali.finance.recording import (
    DecisionRecordingError,
    RuntimeEvaluation,
    decode_evaluation,
    encode_evaluation,
)
from susqali.risk.engine import MarketExposure, RiskSnapshot
from susqali.risk.portfolio import ContractSide, PortfolioPosition, PortfolioSnapshot
from tests.integration.test_decision_journal import CODE, evaluation
from tests.unit.test_financial_decision import MARKET, NOW, request


def exit_request(side: ContractSide = ContractSide.YES) -> FinancialDecisionRequest:
    inputs = request(
        probability=".7" if side is ContractSide.YES else ".3",
        susq_mid=".9" if side is ContractSide.YES else ".1",
    )
    position = PortfolioPosition(MARKET, side, Price.from_string("0.4"), Quantity(3))
    return replace(
        inputs,
        allow_position_exits=True,
        requested_quantity=Quantity(1),
        risk_snapshot=RiskSnapshot(Decimal(99998), (MarketExposure(MARKET, position.cost),)),
        portfolio_snapshot=PortfolioSnapshot(
            (position,), Decimal(100000), Decimal(100000), Decimal(0)
        ),
    )


@pytest.mark.parametrize("side", [ContractSide.YES, ContractSide.NO])
def test_backed_exit_uses_executable_bid_and_replays_deterministically(side: ContractSide) -> None:
    inputs = exit_request(side)
    decision = evaluate_financial_decision(inputs)
    assert decision.disposition is FinanceDisposition.PROPOSE
    assert decision.reason is FinanceReason.EXIT_READY
    assert decision.intent is not None and decision.intent.action is FinancialAction.SELL
    assert decision.intent.side.value == side.value
    assert decision.intent.limit_price.decimal() == Decimal(".85")
    assert decision.intent.quantity.units == 1
    assert decision.intent.net_edge > Decimal(".02")
    assert decision == evaluate_financial_decision(inputs)
    record = RuntimeEvaluation(inputs, decision, 1, "b" * 64, "c" * 64, "d" * 64)
    assert (
        decode_evaluation(encode_evaluation(record, code_revision=CODE), code_revision=CODE)
        == record
    )


@pytest.mark.parametrize(
    "fault",
    ["stale", "unreconciled", "mapping", "pending", "kill", "scenarios", "cash", "order_cap"],
)
def test_exit_keeps_freshness_inventory_and_risk_gates(fault: str) -> None:
    inputs = exit_request()
    if fault == "stale":
        inputs = replace(
            inputs,
            evaluated_at=NOW + timedelta(seconds=6),
            account_as_of=NOW + timedelta(seconds=6),
        )
    elif fault == "unreconciled":
        inputs = replace(inputs, account_reconciled=False)
    elif fault == "mapping":
        inputs = replace(inputs, mapping_approved=False)
    elif fault == "pending":
        inputs = replace(inputs, has_conflicting_order=True)
    elif fault == "kill":
        inputs = replace(
            inputs, portfolio_snapshot=replace(inputs.portfolio_snapshot, kill_switch_active=True)
        )
    elif fault == "scenarios":
        inputs = replace(inputs, outcome_space_verified=False)
    elif fault == "cash":
        inputs = replace(
            inputs, risk_snapshot=replace(inputs.risk_snapshot, free_balance=Decimal(0))
        )
    elif fault == "order_cap":
        inputs = replace(
            inputs, risk_limits=replace(inputs.risk_limits, maximum_order_notional=Decimal(".5"))
        )
    assert evaluate_financial_decision(inputs).disposition is not FinanceDisposition.PROPOSE


def test_exit_size_never_exceeds_whole_owned_shares() -> None:
    inputs = replace(exit_request(), requested_quantity=Quantity(10))
    result = evaluate_financial_decision(inputs)
    assert result.intent is not None and result.intent.quantity.units == 3
    fractional = replace(
        inputs.portfolio_snapshot.positions[0], quantity=fill_quantity(Decimal("1.5"))
    )
    result = evaluate_financial_decision(
        replace(
            inputs, portfolio_snapshot=replace(inputs.portfolio_snapshot, positions=(fractional,))
        )
    )
    assert result.intent is not None and result.intent.quantity.units == 1


def test_unowned_or_still_underpriced_positions_are_not_sold() -> None:
    inputs = replace(
        exit_request(), portfolio_snapshot=replace(exit_request().portfolio_snapshot, positions=())
    )
    decision = evaluate_financial_decision(inputs)
    assert decision.intent is None or decision.intent.action is FinancialAction.BUY
    # A gain versus entry is insufficient: continuing to hold still has edge.
    inputs = exit_request()
    lower = request(probability=".7", susq_mid=".7")
    inputs = replace(inputs, state=lower.state)
    decision = evaluate_financial_decision(inputs)
    assert decision.intent is None or decision.intent.action is FinancialAction.BUY


def test_reference_decline_can_exit_at_a_loss_without_waiting_for_entry_price() -> None:
    inputs = exit_request()
    changed = request(probability=".3", susq_mid=".5")
    position = replace(inputs.portfolio_snapshot.positions[0], entry_price=Price.from_string("0.6"))
    inputs = replace(
        inputs,
        state=changed.state,
        portfolio_snapshot=replace(inputs.portfolio_snapshot, positions=(position,)),
        risk_snapshot=replace(
            inputs.risk_snapshot, contract_exposures=(MarketExposure(MARKET, position.cost),)
        ),
    )
    decision = evaluate_financial_decision(inputs)
    assert decision.intent is not None and decision.intent.action is FinancialAction.SELL
    assert decision.intent.limit_price.ticks < position.entry_price.ticks


def test_legacy_buy_decision_records_remain_exactly_replayable() -> None:
    record = evaluation()
    value = json.loads(encode_evaluation(record, code_revision=CODE))
    value["schema_version"] = 1
    value["inputs"].pop("allow_position_exits")
    value["decision"]["intent"].pop("action")
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    restored = decode_evaluation(raw, code_revision=CODE)
    assert restored == record
    value["inputs"]["allow_position_exits"] = True
    with pytest.raises(DecisionRecordingError):
        decode_evaluation(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode(), code_revision=CODE
        )
