from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier

import pytest

from susqali.app.canary_startup import check_canary_startup
from susqali.domain.values import Identifier
from susqali.execution.account_budget import AccountBudgetError, purchase_account_budget
from susqali.execution.cash_admission import CashAdmissionError, assess_cash_admission
from susqali.execution.intent_store import IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.state_store import AccountSnapshot
from tests.contract.test_susq_account import UUID as TID
from tests.integration.test_atomic_cash_admission import AT, LIMITS, admit, prepare
from tests.integration.test_canary_startup import Reader, now
from tests.integration.test_durable_order_recovery import PROVENANCE, command
from tests.unit.test_purchase_ledger import seed


def test_abandonment_replays_and_releases_only_a_never_sent_hold(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    saved = admit(store, account)
    abandoned = store.abandon_unsent(
        saved.state.order_id, at=AT + timedelta(days=1), expected_revision=saved.revision
    )
    assert abandoned.state.status is OrderStatus.REJECTED
    assert abandoned.unsent_abandonment_verified
    assert SQLiteIntentStore(path).latest(saved.state.order_id) == abandoned
    budget = purchase_account_budget(
        (seed(),),
        (),
        (),
        (abandoned,),
        tournament_id=TID,
        observed_at=AT + timedelta(days=1),
        reported_balance=Decimal(100),
        reported_positions=(),
        projection_sequence=10,
    )
    assert budget.reserved_cash == 0 and budget.available_cash == Decimal(100)
    assert not budget.unresolved_orders and not budget.order_submission_available
    assert budget.snapshot.orders == (abandoned.state,)
    with pytest.raises(IntentStoreError):
        store.claim_submission(
            saved.state.order_id, at=AT + timedelta(days=1), expected_revision=abandoned.revision
        )


def test_startup_accepts_new_proof_after_explicit_never_sent_resolution(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    first = check_canary_startup(Reader(), path, clock=now)
    assert first.account is not None and first.linked_account_fresh
    store = SQLiteIntentStore(path)
    saved = store.reserve(
        Identifier("unused"),
        command(),
        replace(PROVENANCE, account_revision=first.account.revision),
        first.account,
        LIMITS,
        fee_reserve=Decimal(".10"),
        at=now(),
    )
    blocked = check_canary_startup(Reader(), path, clock=now)
    assert blocked.reason == "unsent_reservation_requires_resolution"
    abandoned = store.abandon_unsent(
        saved.state.order_id, at=now(), expected_revision=saved.revision
    )
    reader = Reader()
    fresh = check_canary_startup(reader, path, clock=now)
    assert fresh.linked_account_fresh and fresh.account is not None
    assert fresh.account.revision > first.account.revision
    assert fresh.account.snapshot.orders == (abandoned.state,)
    assert reader.order_reads == 0 and not fresh.order_submission_available


def test_local_rejection_without_abandonment_proof_retains_all_cash(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    rejected = store.event(
        saved.state.order_id,
        Identifier("ordinary-rejection"),
        OrderEvent(OrderEventKind.REJECT),
        at=AT,
        expected_revision=saved.revision,
    )
    assert not rejected.unsent_abandonment_verified
    budget = purchase_account_budget(
        (seed(),),
        (),
        (),
        (rejected,),
        tournament_id=TID,
        observed_at=AT,
        reported_balance=Decimal(100),
        reported_positions=(),
        projection_sequence=10,
    )
    assert budget.reserved_cash == Decimal("1.78")
    assert budget.available_cash == Decimal("98.22")
    with pytest.raises(IntentStoreError):
        store.abandon_unsent(rejected.state.order_id, at=AT, expected_revision=rejected.revision)


@pytest.mark.parametrize("uncertain", [False, True])
def test_claimed_or_uncertain_order_cannot_be_abandoned(tmp_path: Path, uncertain: bool) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    claimed = store.claim_submission(saved.state.order_id, at=AT, expected_revision=saved.revision)
    if uncertain:
        claimed = store.recover_inflight(saved.state.order_id, Identifier("uncertain"), at=AT)
    with pytest.raises(IntentStoreError):
        store.abandon_unsent(saved.state.order_id, at=AT, expected_revision=claimed.revision)
    assert store.latest(saved.state.order_id) == claimed
    assert (
        claimed.cash_admission == saved.cash_admission and not claimed.unsent_abandonment_verified
    )


def test_abandonment_and_submission_compete_under_one_write_lock(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    barrier = Barrier(2)

    def attempt(send: bool) -> bool:
        candidate = SQLiteIntentStore(store.path)
        barrier.wait(timeout=10)
        try:
            action = candidate.claim_submission if send else candidate.abandon_unsent
            action(saved.state.order_id, at=AT, expected_revision=saved.revision)
            return True
        except IntentStoreError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, (False, True)))
    assert sorted(outcomes) == [False, True]
    current = store.latest(saved.state.order_id)
    assert current is not None
    assert current.state.status in (OrderStatus.SUBMITTED, OrderStatus.REJECTED)
    assert current.unsent_abandonment_verified is (current.state.status is OrderStatus.REJECTED)
    assert current.cash_admission == saved.cash_admission


def test_account_refresh_is_required_before_reusing_released_cash(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    abandoned = store.abandon_unsent(saved.state.order_id, at=AT, expected_revision=saved.revision)
    with pytest.raises(IntentStoreError):
        admit(store, account, local="next")
    # Pure calculation demonstrates the new checked account's complete journal
    # shape; only actual durable proof can authorize reserve() in production.
    refreshed = replace(account, snapshot=AccountSnapshot(AT, Decimal(100), (), (abandoned.state,)))
    cash = assess_cash_admission(
        refreshed,
        "synthetic",
        (abandoned,),
        saved.command,
        LIMITS,
        Decimal(".10"),
        at=AT,
    )
    assert cash.available_before == Decimal(100) and cash.gross_after == Decimal("1.78")


@pytest.mark.parametrize("fault", ["status", "venue", "admission", "type"])
def test_structurally_false_abandonment_cannot_release_cash(tmp_path: Path, fault: str) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    abandoned = store.abandon_unsent(saved.state.order_id, at=AT, expected_revision=saved.revision)
    if fault == "status":
        forged = replace(
            abandoned, state=replace(abandoned.state, status=OrderStatus.RISK_APPROVED)
        )
    elif fault == "venue":
        forged = replace(abandoned, state=replace(abandoned.state, venue_order_id=Identifier("1")))
    elif fault == "admission":
        forged = replace(abandoned, cash_admission=None)
    else:
        forged = replace(abandoned, abandoned_before_submission=1)  # type: ignore[arg-type]
    with pytest.raises(AccountBudgetError, match="abandonment_invalid"):
        purchase_account_budget(
            (seed(),),
            (),
            (),
            (forged,),
            tournament_id=TID,
            observed_at=AT,
            reported_balance=Decimal(100),
            reported_positions=(),
            projection_sequence=10,
        )
    refreshed = replace(account, snapshot=AccountSnapshot(AT, Decimal(100), (), (forged.state,)))
    with pytest.raises(CashAdmissionError, match="abandonment_invalid"):
        assess_cash_admission(
            refreshed,
            "synthetic",
            (forged,),
            saved.command,
            LIMITS,
            Decimal(".10"),
            at=AT,
        )
