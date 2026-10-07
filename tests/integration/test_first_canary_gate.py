from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Party, Venue
from susqali.execution.canary_gate import first_canary_financial_gate
from susqali.execution.canary_plan import prepare_first_canary
from susqali.execution.dispatch import (
    SubmissionError,
    SubmissionResponse,
    dispatch_reserved_submission,
)
from susqali.execution.intent_store import DurableIntent
from susqali.execution.orders import OrderStatus
from susqali.execution.susq_orders import PreparedHttpRequest
from susqali.storage.source import exact_json
from tests.contract.test_susq_receipts import response
from tests.integration.test_first_canary_plan import setup
from tests.unit.test_financial_decision import NOW


def allow(saved: DurableIntent, at: datetime) -> None:
    """Synthetic stage permission for tests only."""


def never_send(request: PreparedHttpRequest) -> SubmissionResponse:
    pytest.fail("blocked financial plan reached transport")


def test_same_evidence_is_rechecked_twice_then_sent_once_without_timing_mutation(
    tmp_path: Path,
) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    observations = []
    sent = []

    def authority(saved: DurableIntent, at: datetime) -> None:
        observations.append(saved.state.status)

    gate = first_canary_financial_gate(
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=lambda: False,
        authority_gate=authority,
    )

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        claimed = store.latest(plan.reserved.state.order_id)
        assert claimed is not None and claimed.state.status is OrderStatus.SUBMITTED
        sent.append(request)
        command = plan.reserved.command
        assert command.limit_price is not None
        return SubmissionResponse(
            200,
            exact_json(
                response(
                    price=command.limit_price.decimal(),
                    quantity=command.quantity.units,
                    remainingQuantity=command.quantity.units,
                    quantityTraded=0,
                    totalCost=Decimal(0),
                    fillPrice=None,
                )
            ).encode(),
        )

    original_history = plan.inputs.decision_history
    result = dispatch_reserved_submission(
        store,
        plan.reserved.state.order_id,
        gate=gate,
        send=send,
        clock=lambda: NOW + timedelta(seconds=1),
    )
    assert observations == [OrderStatus.RISK_APPROVED, OrderStatus.SUBMITTED]
    assert len(sent) == 1 and result.state.status is OrderStatus.UNKNOWN
    assert result.cash_admission == plan.reserved.cash_admission
    assert plan.inputs.decision_history == original_history
    assert not plan.submission_authorized
    with pytest.raises(SubmissionError, match="reserved_intent_required"):
        dispatch_reserved_submission(
            store,
            plan.reserved.state.order_id,
            gate=gate,
            send=send,
            clock=lambda: NOW,
        )
    assert len(sent) == 1


@pytest.mark.parametrize("venue", list(Venue))
@pytest.mark.parametrize("after_claim", [False, True])
@pytest.mark.parametrize("change", ["disconnect", "same_id_new_price", "new_event"])
def test_required_source_change_blocks_both_sides_of_claim(
    tmp_path: Path,
    venue: Venue,
    after_claim: bool,
    change: str,
) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    state = plan.inputs.state
    stream = next(item for item in state.streams if item.key.venue is venue)
    assert stream.quote is not None
    if change == "disconnect":
        changed = state.invalidate_stream(venue, stream.key.venue_market_id)
    else:
        quote = replace(
            stream.quote,
            bid_size=Decimal(200) if change == "same_id_new_price" else stream.quote.bid_size,
            event_id=Identifier("new-event") if change == "new_event" else stream.quote.event_id,
        )
        changed = state.accept_snapshot(quote)
    calls = 0

    def read_state() -> CanonicalMarketState:
        nonlocal calls
        calls += 1
        return state if after_claim and calls == 1 else changed

    gate = first_canary_financial_gate(
        plan,
        read_state=read_state,
        kill_switch=lambda: False,
        authority_gate=allow,
    )
    with pytest.raises(SubmissionError):
        dispatch_reserved_submission(
            store,
            plan.reserved.state.order_id,
            gate=gate,
            send=never_send,
            clock=lambda: NOW,
        )
    current = store.latest(plan.reserved.state.order_id)
    assert current is not None
    assert current.state.status is (
        OrderStatus.REJECTED if after_claim else OrderStatus.RISK_APPROVED
    )
    assert current.unsent_abandonment_verified is after_claim
    assert current.cash_admission == plan.reserved.cash_admission


@pytest.mark.parametrize("control", [True, None, 0, "false"])
@pytest.mark.parametrize("after_claim", [False, True])
def test_kill_switch_must_be_explicitly_clear_on_each_check(
    tmp_path: Path,
    control: Any,
    after_claim: bool,
) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    calls = 0

    def kill_switch() -> bool:
        nonlocal calls
        calls += 1
        return False if after_claim and calls == 1 else cast(bool, control)

    gate = first_canary_financial_gate(
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=kill_switch,
        authority_gate=allow,
    )
    with pytest.raises(SubmissionError):
        dispatch_reserved_submission(
            store,
            plan.reserved.state.order_id,
            gate=gate,
            send=never_send,
            clock=lambda: NOW,
        )
    current = store.latest(plan.reserved.state.order_id)
    assert current is not None
    assert current.state.status is (
        OrderStatus.REJECTED if after_claim else OrderStatus.RISK_APPROVED
    )
    assert current.unsent_abandonment_verified is after_claim
    assert current.cash_admission == plan.reserved.cash_admission


@pytest.mark.parametrize("after_claim", [False, True])
def test_stage_authority_is_mandatory_and_rechecked(tmp_path: Path, after_claim: bool) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    calls = 0

    def authority(saved: DurableIntent, at: datetime) -> None:
        nonlocal calls
        calls += 1
        if not after_claim or calls == 2:
            raise OSError("private-stage-error")

    gate = first_canary_financial_gate(
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=lambda: False,
        authority_gate=authority,
    )
    with pytest.raises(SubmissionError) as caught:
        dispatch_reserved_submission(
            store,
            plan.reserved.state.order_id,
            gate=gate,
            send=never_send,
            clock=lambda: NOW,
        )
    assert "private" not in str(caught.value)
    current = store.latest(plan.reserved.state.order_id)
    assert current is not None
    assert current.state.status is (
        OrderStatus.REJECTED if after_claim else OrderStatus.RISK_APPROVED
    )
    assert current.unsent_abandonment_verified is after_claim


def test_financial_recheck_uses_actual_time_and_preserves_reservation(tmp_path: Path) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    gate = first_canary_financial_gate(
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=lambda: False,
        authority_gate=allow,
    )
    with pytest.raises(SubmissionError, match="financial_recheck_denied"):
        gate(plan.reserved, NOW + timedelta(seconds=6))
    assert store.latest(plan.reserved.state.order_id) == plan.reserved


@pytest.mark.parametrize("after_claim", [False, True])
def test_source_expiry_blocks_while_the_account_is_still_fresh(
    tmp_path: Path,
    after_claim: bool,
) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    inputs = kwargs["inputs"]
    old = CanonicalMarketState()
    for stream in inputs.state.streams:
        assert stream.quote is not None
        old = old.accept_snapshot(
            replace(
                stream.quote,
                event_timestamp=NOW - timedelta(seconds=4),
                received_timestamp=NOW - timedelta(seconds=4),
            )
        )
    kwargs["inputs"] = replace(inputs, state=old)
    from susqali.finance.decision import evaluate_financial_decision

    proposal = evaluate_financial_decision(kwargs["inputs"])
    assert proposal.intent is not None
    kwargs["provenance"] = replace(
        kwargs["provenance"],
        decision_id=proposal.intent.timing_intent.intent_id,
    )
    plan = prepare_first_canary(store, **kwargs)
    calls = 0

    def clock() -> datetime:
        nonlocal calls
        calls += 1
        return NOW if after_claim and calls == 1 else NOW + timedelta(seconds=2)

    gate = first_canary_financial_gate(
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=lambda: False,
        authority_gate=allow,
    )
    with pytest.raises(SubmissionError):
        dispatch_reserved_submission(
            store,
            plan.reserved.state.order_id,
            gate=gate,
            send=never_send,
            clock=clock,
        )
    saved = store.latest(plan.reserved.state.order_id)
    assert saved is not None
    assert saved.state.status is (
        OrderStatus.REJECTED if after_claim else OrderStatus.RISK_APPROVED
    )
    assert saved.unsent_abandonment_verified is after_claim
    assert saved.cash_admission == plan.reserved.cash_admission


def test_unrelated_market_updates_do_not_invalidate_the_bound_evidence(tmp_path: Path) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    stream = plan.inputs.state.streams[0]
    assert stream.quote is not None
    unrelated = replace(
        stream.quote,
        market=replace(stream.market, party=Party.REPUBLICAN),
        venue_market_id=Identifier("unrelated-market"),
        event_id=Identifier("unrelated-event"),
    )
    state = plan.inputs.state.accept_snapshot(unrelated)
    gate = first_canary_financial_gate(
        plan,
        read_state=lambda: state,
        kill_switch=lambda: False,
        authority_gate=allow,
    )
    gate(plan.reserved, NOW + timedelta(seconds=1))


@pytest.mark.parametrize("fault", ["changed", "aged"])
def test_held_market_liquidation_evidence_is_bound_at_submission(
    tmp_path: Path, fault: str
) -> None:
    from susqali.execution.account_finance import bind_account_financial_inputs
    from susqali.execution.state_store import PositionRecord, SQLiteStateStore
    from susqali.finance.decision import evaluate_financial_decision
    from susqali.risk.portfolio import ContractSide
    from tests.unit.test_financial_decision import MARKET
    from tests.unit.test_purchase_ledger import TID, seed, trade

    store, kwargs = setup(tmp_path / "shared.sqlite3")
    held_market = replace(MARKET, district="03")
    state = kwargs["inputs"].state
    quote = next(s.quote for s in state.streams if s.key.venue is Venue.SUSQ)
    assert quote is not None
    held_quote = replace(
        quote,
        market=held_market,
        venue_market_id=Identifier("37"),
        event_id=Identifier("held-mark"),
        event_timestamp=NOW - timedelta(seconds=4),
        received_timestamp=NOW - timedelta(seconds=4),
    )
    state = state.accept_snapshot(held_quote)
    account = SQLiteStateStore(store.path).append_with_economic_history(
        "held-account",
        replace(
            kwargs["account"].snapshot,
            captured_at=NOW + timedelta(milliseconds=1),
            balance=Decimal("99999.58"),
            positions=(
                PositionRecord(
                    Identifier("37"),
                    Identifier("320"),
                    ContractSide.YES,
                    Decimal(1),
                    Decimal(".42"),
                ),
            ),
        ),
        (
            replace(seed(), amount=Decimal(100000)),
            replace(
                trade(),
                at=NOW,
                quantity=Decimal(1),
                exchange_id=Identifier("37"),
                market_id=Identifier("320"),
            ),
        ),
        tournament_id=TID,
        proof_scope="linked_one_side_purchase_budget",
    )
    bindings = {
        Identifier("36"): (Identifier("318"), MARKET),
        Identifier("37"): (Identifier("320"), held_market),
    }
    inputs = bind_account_financial_inputs(
        replace(kwargs["inputs"], state=state),
        account,
        store.all(),
        kwargs["policy"],
        bindings,
        at=NOW + timedelta(milliseconds=1),
    )
    decision = evaluate_financial_decision(inputs)
    assert decision.intent is not None
    kwargs.update(
        inputs=inputs,
        at=NOW + timedelta(milliseconds=1),
        account=account,
        market_bindings=bindings,
        provenance=replace(
            kwargs["provenance"],
            account_revision=account.revision,
            decision_id=decision.intent.timing_intent.intent_id,
        ),
    )
    plan = prepare_first_canary(store, **kwargs)
    current = (
        state.accept_snapshot(replace(held_quote, bid_size=Decimal(1)))
        if fault == "changed"
        else state
    )
    gate = first_canary_financial_gate(
        plan, read_state=lambda: current, kill_switch=lambda: False, authority_gate=allow
    )
    with pytest.raises(SubmissionError, match=r"source_evidence_changed|position_mark_stale"):
        gate(plan.reserved, NOW + timedelta(seconds=2))


@pytest.mark.parametrize("fault", ["model", "command", "provenance", "time", "source_type"])
def test_plan_binding_cannot_be_changed_to_bypass_recheck(tmp_path: Path, fault: str) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    saved = plan.reserved
    at = NOW
    if fault == "model":
        plan = replace(plan, inputs=replace(plan.inputs, mapping_approved=False))
    elif fault == "command":
        saved = replace(saved, command=replace(saved.command, exchange_id=Identifier("37")))
    elif fault == "provenance":
        saved = replace(saved, provenance=replace(saved.provenance, model_hash="d" * 64))
    elif fault == "time":
        at -= timedelta(seconds=1)
    gate = first_canary_financial_gate(
        plan,
        read_state=lambda: (
            cast(CanonicalMarketState, None) if fault == "source_type" else plan.inputs.state
        ),
        kill_switch=lambda: False,
        authority_gate=allow,
    )
    with pytest.raises(SubmissionError):
        gate(saved, at)
    assert store.latest(plan.reserved.state.order_id) == plan.reserved
