from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Venue
from susqali.execution.canary_cycle import attempt_first_canary
from susqali.execution.canary_plan import CanaryPlanError, prepare_first_canary
from susqali.execution.dispatch import SubmissionResponse
from susqali.execution.intent_store import DurableIntent, IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore
from susqali.execution.susq_orders import IdempotencyKey, PreparedHttpRequest
from susqali.finance.decision import evaluate_financial_decision
from susqali.storage.source import exact_json
from tests.contract.test_susq_receipts import response
from tests.integration.test_first_canary_gate import allow
from tests.integration.test_first_canary_plan import setup
from tests.unit.test_financial_decision import NOW
from tests.unit.test_purchase_ledger import TID, seed


@pytest.mark.parametrize("fault", ["source", "kill", "authority", "stale", "callback"])
def test_preclaim_denial_abandons_without_sending(tmp_path: Path, fault: str) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    state = plan.inputs.state
    if fault == "source":
        state = state.invalidate_stream(Venue.SUSQ, Identifier("36"))

    def read_state() -> CanonicalMarketState:
        if fault == "callback":
            raise OSError("private-read-error")
        return state

    def authority(saved: DurableIntent, at: datetime) -> None:
        if fault == "authority":
            raise OSError("private-authority-error")

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        pytest.fail("unsent abandonment called transport")

    result = attempt_first_canary(
        store,
        plan,
        read_state=read_state,
        kill_switch=lambda: fault == "kill",
        authority_gate=authority,
        send=send,
        clock=lambda: NOW + timedelta(seconds=6) if fault == "stale" else NOW,
    )
    assert result.reason == "unsent_plan_abandoned_account_refresh_required"
    assert result.intent is not None and result.intent.unsent_abandonment_verified
    assert store.latest(plan.reserved.state.order_id) == result.intent
    assert result.intent.cash_admission == plan.reserved.cash_admission
    assert not result.retry_available and "private" not in repr(result)
    with pytest.raises(CanaryPlanError):
        prepare_first_canary(store, **kwargs)


@pytest.mark.parametrize("fault", ["source", "kill", "authority", "timeout", "receipt"])
def test_postclaim_refusals_withdraw_only_proven_unsent_orders(tmp_path: Path, fault: str) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    reads = kills = permissions = sends = 0

    def read_state() -> CanonicalMarketState:
        nonlocal reads
        reads += 1
        state = plan.inputs.state
        return (
            state.invalidate_stream(Venue.SUSQ, Identifier("36"))
            if fault == "source" and reads == 2
            else state
        )

    def kill_switch() -> bool:
        nonlocal kills
        kills += 1
        return fault == "kill" and kills == 2

    def authority(saved: DurableIntent, at: datetime) -> None:
        nonlocal permissions
        permissions += 1
        if fault == "authority" and permissions == 2:
            raise OSError("private-permission")

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        nonlocal sends
        sends += 1
        if fault == "timeout":
            raise OSError("private-response")
        return SubmissionResponse(200, b"{}")

    result = attempt_first_canary(
        store,
        plan,
        read_state=read_state,
        kill_switch=kill_switch,
        authority_gate=authority,
        send=send,
        clock=lambda: NOW,
    )
    assert result.intent is not None
    uncertain = fault in ("timeout", "receipt")
    assert result.intent.state.status is (
        OrderStatus.UNKNOWN if uncertain else OrderStatus.REJECTED
    )
    assert result.intent.cash_admission == plan.reserved.cash_admission
    assert result.intent.unsent_abandonment_verified is not uncertain
    assert not result.retry_available
    assert sends == (1 if fault in ("timeout", "receipt") else 0)
    repeated = attempt_first_canary(
        store,
        plan,
        read_state=read_state,
        kill_switch=kill_switch,
        authority_gate=authority,
        send=send,
        clock=lambda: NOW,
    )
    assert repeated.intent == result.intent and "private" not in repr(result)
    assert sends == (1 if fault in ("timeout", "receipt") else 0)


def test_valid_simulated_receipt_remains_unknown_with_reserved_funds(tmp_path: Path) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    sends = 0

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        nonlocal sends
        sends += 1
        cmd = plan.reserved.command
        assert cmd.limit_price is not None
        return SubmissionResponse(
            200,
            exact_json(
                response(
                    price=cmd.limit_price.decimal(),
                    quantity=cmd.quantity.units,
                    remainingQuantity=cmd.quantity.units,
                    quantityTraded=0,
                    totalCost=Decimal(0),
                    fillPrice=None,
                )
            ).encode(),
        )

    result = attempt_first_canary(
        store,
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=lambda: False,
        authority_gate=allow,
        send=send,
        clock=lambda: NOW,
    )
    assert result.reason == "submitted_receipt_requires_reconciliation" and sends == 1
    assert result.intent is not None and result.intent.state.status is OrderStatus.UNKNOWN
    assert result.intent.placement_receipt is not None
    assert result.intent.cash_admission == plan.reserved.cash_admission


def test_competing_send_claim_cannot_be_abandoned(tmp_path: Path) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)

    def authority(saved: DurableIntent, at: datetime) -> None:
        store.claim_submission(saved.state.order_id, at=at, expected_revision=saved.revision)

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        pytest.fail("losing dispatcher sent")

    result = attempt_first_canary(
        store,
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=lambda: False,
        authority_gate=authority,
        send=send,
        clock=lambda: NOW,
    )
    assert result.intent is not None and result.intent.state.status is OrderStatus.SUBMITTED
    assert not result.intent.abandoned_before_submission
    assert result.intent.cash_admission == plan.reserved.cash_admission


def test_unreadable_journal_never_guesses_that_reservation_can_be_released(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)

    def unavailable(*args: object) -> None:
        raise OSError("private-store-error")

    monkeypatch.setattr(store, "latest", unavailable)
    result = attempt_first_canary(
        store,
        plan,
        read_state=lambda: plan.inputs.state,
        kill_switch=lambda: False,
        authority_gate=allow,
        send=lambda _: SubmissionResponse(200, b"{}"),
        clock=lambda: NOW,
    )
    assert result.reason == "intent_state_unavailable_or_changed" and result.intent is None
    assert "private" not in repr(result) and not result.retry_available
    assert SQLiteIntentStore(store.path).latest(plan.reserved.state.order_id) == plan.reserved


def test_process_death_keeps_durable_claim(tmp_path: Path) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)

    def send(request: PreparedHttpRequest) -> SubmissionResponse:
        raise SystemExit("simulated death")

    with pytest.raises(SystemExit):
        attempt_first_canary(
            store,
            plan,
            read_state=lambda: plan.inputs.state,
            kill_switch=lambda: False,
            authority_gate=allow,
            send=send,
            clock=lambda: NOW,
        )
    recovered = SQLiteIntentStore(store.path).latest(plan.reserved.state.order_id)
    assert recovered is not None and recovered.state.status is OrderStatus.SUBMITTED
    assert recovered.cash_admission == plan.reserved.cash_admission


def test_abandoned_plan_can_be_replaced_only_after_new_account_proof(tmp_path: Path) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    abandoned = store.abandon_unsent(
        plan.reserved.state.order_id,
        at=NOW,
        expected_revision=plan.reserved.revision,
    )
    with pytest.raises(CanaryPlanError):
        prepare_first_canary(store, **kwargs)
    at = NOW + timedelta(seconds=1)
    account = SQLiteStateStore(store.path).append_with_economic_history(
        "fresh-after-abandonment",
        AccountSnapshot(at, Decimal(100000), (), (abandoned.state,)),
        (replace(seed(), amount=Decimal(100000)),),
        tournament_id=TID,
        proof_scope="linked_one_side_purchase_budget",
    )
    inputs = replace(kwargs["inputs"], evaluated_at=at, account_as_of=at)
    decision = evaluate_financial_decision(inputs)
    assert decision.intent is not None
    kwargs.update(
        inputs=inputs,
        account=account,
        at=at,
        local_id=Identifier("next-plan"),
        idempotency_key=IdempotencyKey("next-plan-key"),
        provenance=replace(
            kwargs["provenance"],
            account_revision=account.revision,
            decision_id=decision.intent.timing_intent.intent_id,
        ),
    )
    next_plan = prepare_first_canary(store, **kwargs)
    assert next_plan.reserved.cash_admission is not None
    assert next_plan.reserved.cash_admission.available_before == Decimal(100000)
    assert next_plan.reserved.cash_admission.gross_after == Decimal("5.10")
    assert len(store.all()) == 2 and not next_plan.submission_authorized


def test_resolved_plan_idempotency_key_cannot_be_used_for_another_order(tmp_path: Path) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    plan = prepare_first_canary(store, **kwargs)
    abandoned = store.abandon_unsent(
        plan.reserved.state.order_id,
        at=NOW,
        expected_revision=plan.reserved.revision,
    )
    account = SQLiteStateStore(store.path).append_with_economic_history(
        "fresh-after-abandonment",
        AccountSnapshot(NOW + timedelta(seconds=1), Decimal(100000), (), (abandoned.state,)),
        (replace(seed(), amount=Decimal(100000)),),
        tournament_id=TID,
        proof_scope="linked_one_side_purchase_budget",
    )
    with pytest.raises(IntentStoreError, match="registration_conflict"):
        store.reserve(
            Identifier("another-local-id"),
            plan.reserved.command,
            replace(plan.reserved.provenance, account_revision=account.revision),
            account,
            kwargs["policy"].cash,
            fee_reserve=Decimal(".10"),
            at=NOW + timedelta(seconds=1),
        )
    assert store.all() == (abandoned,)
