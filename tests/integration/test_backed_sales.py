"""No network: exercise durable sale admission, receipt binding and REST recovery."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.readonly import SusqContractError
from susqali.adapters.susq.receipts import parse_placement_receipt, placement_request_digest
from susqali.domain.values import Identifier, Quantity
from susqali.execution.account_budget import purchase_account_budget
from susqali.execution.cash_admission import CashAdmissionLimits, cash_hold, share_hold
from susqali.execution.intent_store import DurableIntent, IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderFill, OrderState, OrderStatus
from susqali.execution.purchase_ledger import reconstruct_purchases
from susqali.execution.recovery import recover_known_order
from susqali.execution.state_store import AccountSnapshot, PositionRecord, SQLiteStateStore
from susqali.execution.susq_orders import IdempotencyKey, OrderAction
from susqali.risk.portfolio import ContractSide
from susqali.storage.source import exact_json
from tests.contract.test_susq_order_reads import wire
from tests.contract.test_susq_receipts import plain_economics, response
from tests.integration.test_atomic_cash_admission import AT
from tests.integration.test_durable_order_recovery import (
    CHECKED,
    LOCAL,
    PROVENANCE,
    T0,
    WitnessReader,
    command,
)
from tests.unit.test_cash_trade_ledger import history
from tests.unit.test_purchase_ledger import MARKET, NOW, OBSERVED, TID, seed


@pytest.mark.parametrize("side", [ContractSide.YES, ContractSide.NO])
def test_sale_reserves_owned_shares_across_restart_without_spending_proceeds(
    tmp_path: Path, side: ContractSide
) -> None:
    path = tmp_path / "sales.sqlite3"
    intents = SQLiteIntentStore(path)
    states = SQLiteStateStore(path)
    cmd = replace(command(side=side), action=OrderAction.SELL)
    assert cmd.tournament_id is not None
    positions = (PositionRecord(cmd.exchange_id, MARKET, side, Decimal(4), Decimal(2)),)
    account = states.append_with_economic_history(
        "holding",
        AccountSnapshot(OBSERVED, Decimal(100), positions, ()),
        (seed(),),
        tournament_id=cmd.tournament_id.value,
        proof_scope="linked_cash_trades",
    )
    limits = CashAdmissionLimits(Decimal(10), Decimal(100), Decimal(100), allow_sales=True)
    saved = intents.reserve(
        LOCAL, cmd, PROVENANCE, account, limits, fee_reserve=Decimal(".1"), at=AT
    )
    assert saved.cash_admission is not None
    assert saved.cash_admission.available_after == Decimal("99.9")
    assert cash_hold(saved) == Decimal(".1") and share_hold(saved) == 4
    restarted = SQLiteIntentStore(path)
    assert restarted.latest(LOCAL) == saved
    account = states.append_with_economic_history(
        "reserved",
        AccountSnapshot(AT, Decimal(100), positions, (saved.state,)),
        (seed(),),
        tournament_id=cmd.tournament_id.value,
        proof_scope="linked_cash_trades",
    )
    with pytest.raises(IntentStoreError):
        restarted.reserve(
            Identifier("second"),
            replace(cmd, idempotency_key=IdempotencyKey("second")),
            replace(PROVENANCE, account_revision=account.revision),
            account,
            limits,
            fee_reserve=Decimal(0),
            at=AT,
        )
    assert len(restarted.all()) == 1


@pytest.mark.parametrize("side", [ContractSide.YES, ContractSide.NO])
@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("bad_price", [False, True])
def test_sale_recovery_requires_fill_price_at_or_above_limit(
    tmp_path: Path, side: ContractSide, full: bool, bad_price: bool
) -> None:
    path = tmp_path / "recovery.sqlite3"
    store = SQLiteIntentStore(path)
    cmd = replace(command(side=side), action=OrderAction.SELL)
    pending = store.register(LOCAL, cmd, PROVENANCE, at=T0)
    pending = store.event(
        LOCAL,
        Identifier("submit"),
        OrderEvent(OrderEventKind.SUBMIT),
        at=T0,
        expected_revision=pending.revision,
    )
    row = response(
        action="sell", side=side.value, all=plain_economics(netBuyingPowerImpact=Decimal("-1.26"))
    )
    store.placement_response(
        LOCAL,
        Identifier("receipt"),
        exact_json(row).encode(),
        request_sha256=placement_request_digest(cmd, prepared_at=T0),
        at=CHECKED,
        expected_revision=pending.revision,
    )

    class SaleReader(WitnessReader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            import json

            reply = super().get_order(*args, **kwargs)
            data = json.loads(reply.body, parse_float=Decimal)
            if kwargs.get("fills"):
                data["data"][0]["price"] = data["avgFillPrice"] = Decimal(
                    ".41" if bad_price else ".43"
                )
            else:
                data["action"] = "sell"
            return PublicResponse(200, wire(data))

    result = recover_known_order(
        SQLiteIntentStore(path),
        SaleReader(side=side.value, full=full),
        LOCAL,
        Identifier("recover"),
        clock=lambda: CHECKED,
    )
    assert result.intent.state.status is (
        OrderStatus.UNKNOWN
        if bad_price
        else OrderStatus.FILLED
        if full
        else OrderStatus.PARTIALLY_FILLED
    )
    assert share_hold(result.intent) == (4 if bad_price else 0 if full else 1)
    assert not result.order_submission_available


@pytest.mark.parametrize("fault", ["converted", "positive_impact", "side", "advance"])
def test_canonicalized_or_non_cash_sale_receipt_is_rejected(fault: str) -> None:
    cmd = replace(command(), action=OrderAction.SELL, quantity=Quantity(4))
    row = response(action="sell", all=plain_economics(netBuyingPowerImpact=Decimal("-1.26")))
    if fault == "converted":
        row.update(action="buy", side="no", price=Decimal(".58"))
    elif fault == "positive_impact":
        row["all"]["netBuyingPowerImpact"] = Decimal("1.26")
    elif fault == "side":
        row["side"] = "no"
    else:
        row["all"]["outstandingAdvanceAfter"] = Decimal(".01")
    with pytest.raises(SusqContractError):
        parse_placement_receipt(
            exact_json(row).encode(),
            cmd,
            prepared_at=T0,
            request_sha256=placement_request_digest(cmd, prepared_at=T0),
            received_at=CHECKED,
        )


@pytest.mark.parametrize("side", [ContractSide.YES, ContractSide.NO])
@pytest.mark.parametrize("sale_price", [".8", ".1"])
def test_account_proof_round_trip_releases_cash_and_preserves_realized_losses(
    tmp_path: Path, side: ContractSide, sale_price: str
) -> None:
    from datetime import timedelta

    from susqali.domain.values import Price

    entries, orders, fills = history(side.value, "4", sale_price)
    intents = []
    previous = None
    states = SQLiteStateStore(tmp_path / "round-trip.sqlite3")
    for i, row in enumerate(orders, 1):
        f = fills[i - 1]
        qty = Quantity(int(abs(f.signed_quantity)))
        cmd = replace(
            command(side=side),
            quantity=qty,
            action=OrderAction(row.action),
            limit_price=Price.from_string(str(row.price)),
            tournament_id=Identifier(TID),
            idempotency_key=IdempotencyKey(f"trade-{i}"),
        )
        intents.append(
            DurableIntent(
                4,
                cmd,
                PROVENANCE,
                NOW,
                f.filled_at,
                OrderState(
                    Identifier(f"local-{i}"),
                    qty,
                    OrderStatus.FILLED,
                    qty,
                    Identifier(str(i)),
                    (OrderFill(Identifier(str(i)), qty),),
                ),
            )
        )
        observed = f.filled_at + timedelta(milliseconds=1)
        ledger = reconstruct_purchases(
            entries[: i + 1],
            orders[:i],
            fills[:i],
            tournament_id=TID,
            observed_at=observed,
            allow_sales=True,
        )
        proof = purchase_account_budget(
            entries[: i + 1],
            orders[:i],
            fills[:i],
            tuple(intents),
            tournament_id=TID,
            observed_at=observed,
            reported_balance=ledger.balance,
            reported_positions=ledger.positions,
            projection_sequence=i,
            previous_snapshot=previous,
            allow_sales=True,
        )
        assert not proof.unresolved_orders and proof.reserved_cash == 0
        saved = states.append_with_economic_history(
            f"stage-{i}",
            proof.snapshot,
            entries[: i + 1],
            tournament_id=TID,
            proof_scope="linked_cash_trades",
        )
        reopened = SQLiteStateStore(tmp_path / "round-trip.sqlite3").latest()
        assert reopened == saved
        previous = proof.snapshot
    assert previous is not None and previous.positions == ()
    assert previous.balance == (Decimal("101.6") if sale_price == ".8" else Decimal("98.8"))


@pytest.mark.parametrize("side", [ContractSide.YES, ContractSide.NO])
def test_repeated_plan_binds_owned_position_to_exact_sell_command(
    tmp_path: Path, side: ContractSide
) -> None:
    from datetime import timedelta

    from susqali.execution.account_finance import bind_account_financial_inputs
    from susqali.execution.canary_plan import prepare_first_canary
    from susqali.execution.intent_store import IntentProvenance
    from susqali.finance.decision import FinancialAction, evaluate_financial_decision
    from susqali.operations.canary_config import CanaryPolicy, load_canary_policy
    from tests.unit.test_financial_decision import MARKET as KEY
    from tests.unit.test_position_exits import exit_request

    inputs = exit_request(side)
    inputs = replace(
        inputs,
        portfolio_limits=replace(
            inputs.portfolio_limits,
            maximum_gross_exposure=Decimal(1000),
            maximum_scenario_loss=Decimal(1000),
        ),
    )
    from susqali.domain.market_state import CanonicalMarketState

    exchange = Identifier("36")
    inputs = replace(
        inputs,
        state=CanonicalMarketState(
            tuple(
                replace(
                    s,
                    key=replace(s.key, venue_market_id=exchange),
                    quote=replace(s.quote, venue_market_id=exchange),
                )
                if s.key.venue.value == "susq" and s.quote is not None
                else s
                for s in inputs.state.streams
            )
        ),
    )
    path = tmp_path / "plan.sqlite3"
    store = SQLiteIntentStore(path)
    account = SQLiteStateStore(path).append_with_economic_history(
        "holding",
        AccountSnapshot(
            NOW,
            Decimal(99998),
            (PositionRecord(exchange, MARKET, side, Decimal(3), Decimal("1.2")),),
            (),
        ),
        (replace(seed(), amount=Decimal(100000)),),
        tournament_id=TID,
        proof_scope="linked_cash_trades",
    )
    policy = CanaryPolicy(replace(load_canary_policy().cash, allow_sales=True))
    bindings = {exchange: (MARKET, KEY)}
    bound = bind_account_financial_inputs(inputs, account, (), policy, bindings, at=NOW)
    decision = evaluate_financial_decision(bound)
    assert decision.intent is not None and decision.intent.action is FinancialAction.SELL
    plan = prepare_first_canary(
        store,
        bound,
        account,
        policy,
        execution_market=KEY,
        exchange_id=exchange,
        tournament_id=Identifier(TID),
        local_id=LOCAL,
        idempotency_key=IdempotencyKey("exit"),
        provenance=IntentProvenance(
            decision.intent.timing_intent.intent_id,
            policy.configuration_hash,
            "b" * 64,
            "c" * 64,
            account.revision,
        ),
        fee_reserve=Decimal(0),
        expiration_at=NOW + timedelta(minutes=1),
        at=NOW,
        market_bindings=bindings,
    )
    assert plan.reserved.command.action is OrderAction.SELL
    assert plan.reserved.command.side is side
    assert plan.reserved.command.quantity.units == 1
    assert plan.reserved.cash_admission is not None
    assert plan.reserved.cash_admission.available_after == account.snapshot.balance
    assert not plan.submission_authorized
