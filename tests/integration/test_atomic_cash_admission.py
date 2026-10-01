import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from pathlib import Path
from threading import Barrier

import pytest

from susqali.domain.values import Identifier
from susqali.execution.cash_admission import CashAdmissionLimits
from susqali.execution.intent_store import DurableIntent, IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore, StoredSnapshot
from susqali.execution.susq_orders import IdempotencyKey
from tests.integration.test_durable_order_recovery import PROVENANCE, command
from tests.unit.test_purchase_ledger import OBSERVED, seed

LIMITS = CashAdmissionLimits(Decimal(2), Decimal(4), Decimal(95))
AT = OBSERVED + timedelta(seconds=1)


def prepare(
    path: Path, *, scope: str = "linked_one_side_purchase_budget"
) -> tuple[SQLiteIntentStore, StoredSnapshot]:
    intents = SQLiteIntentStore(path)
    state = SQLiteStateStore(path)
    cmd = command()
    assert cmd.tournament_id is not None
    saved = state.append_with_economic_history(
        "flat",
        AccountSnapshot(OBSERVED, Decimal(100), (), ()),
        (seed(),),
        tournament_id=cmd.tournament_id.value,
        proof_scope=scope,
    )
    return intents, saved


def admit(
    store: SQLiteIntentStore,
    account: StoredSnapshot,
    *,
    local: str = "first",
    limits: CashAdmissionLimits = LIMITS,
    at: datetime = AT,
) -> DurableIntent:
    cmd = replace(command(), idempotency_key=IdempotencyKey(local + "-key"))
    return store.reserve(
        Identifier(local),
        cmd,
        replace(PROVENANCE, account_revision=account.revision),
        account,
        limits,
        fee_reserve=Decimal(".10"),
        at=at,
    )


def test_cash_admission_is_durable_and_idempotent_without_send_authority(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    saved = admit(store, account)
    assert saved.cash_admission is not None
    assert saved.cash_admission.order_notional == Decimal("1.78")
    assert saved.cash_admission.available_after == Decimal("98.22")
    assert saved.state.status is OrderStatus.RISK_APPROVED
    assert admit(SQLiteIntentStore(path), account) == saved
    assert SQLiteIntentStore(path).all() == (saved,)
    with pytest.raises(IntentStoreError, match="conflict"):
        admit(store, account, limits=replace(LIMITS, maximum_order_notional=Decimal(3)))


def test_two_concurrent_decisions_cannot_consume_one_account_revision(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    barrier = Barrier(2)

    def attempt(local: str) -> bool:
        candidate = SQLiteIntentStore(path)
        barrier.wait(timeout=10)
        try:
            admit(candidate, account, local=local)
            return True
        except IntentStoreError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ("one", "two")))
    assert sorted(outcomes) == [False, True]
    assert len(store.all()) == 1
    winner = store.all()[0]
    assert winner.cash_admission is not None
    assert winner.cash_admission.available_after == Decimal("98.22")


@pytest.mark.parametrize("fault", ["order", "gross", "cash", "zero"])
def test_failed_caps_cannot_commit_intent_or_spend_cash(tmp_path: Path, fault: str) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    limits = LIMITS
    if fault == "order":
        limits = replace(limits, maximum_order_notional=Decimal(1))
    elif fault == "gross":
        limits = replace(limits, maximum_gross_exposure=Decimal(1))
    elif fault == "cash":
        limits = replace(limits, minimum_cash=Decimal(99))
    else:
        limits = CashAdmissionLimits(Decimal(0), Decimal(0), Decimal(0))
    with pytest.raises(IntentStoreError):
        admit(store, account, limits=limits)
    assert store.all() == ()


@pytest.mark.parametrize(
    "fault", ["scope", "separate_database", "stale", "future", "revision", "digest"]
)
def test_unverified_or_changed_account_evidence_cannot_admit(tmp_path: Path, fault: str) -> None:
    store, account = prepare(
        tmp_path / "shared.sqlite3",
        scope="economic_history_only" if fault == "scope" else "linked_one_side_purchase_budget",
    )
    at = AT
    if fault == "separate_database":
        store = SQLiteIntentStore(tmp_path / "different.sqlite3")
    elif fault == "stale":
        at = OBSERVED + timedelta(seconds=6)
    elif fault == "future":
        at = OBSERVED - timedelta(seconds=1)
    elif fault == "revision":
        account = replace(account, revision=2)
    elif fault == "digest":
        account = replace(account, snapshot=replace(account.snapshot, balance=Decimal(101)))
    with pytest.raises(IntentStoreError):
        store.reserve(
            Identifier("first"),
            command(),
            replace(PROVENANCE, account_revision=account.revision),
            account,
            LIMITS,
            fee_reserve=Decimal(".10"),
            at=at,
        )
    assert store.all() == ()


def test_new_account_revision_does_not_erase_prior_cash_reservation(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    store, first = prepare(path)
    original = admit(store, first)
    cmd = command()
    assert cmd.tournament_id is not None
    second = SQLiteStateStore(path).append_with_economic_history(
        "second",
        AccountSnapshot(AT, Decimal(100), (), (original.state,)),
        (seed(),),
        tournament_id=cmd.tournament_id.value,
        proof_scope="linked_one_side_purchase_budget",
    )
    saved = admit(store, second, local="second")
    assert saved.cash_admission is not None
    assert saved.cash_admission.available_before == Decimal("98.22")
    assert saved.cash_admission.available_after == Decimal("96.44")
    assert saved.cash_admission.gross_after == Decimal("3.56")
    assert len(SQLiteIntentStore(path).all()) == 2


def test_unknown_and_unreserved_legacy_state_block_new_admission(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    original = admit(store, account)
    submitted = store.event(
        Identifier("first"),
        Identifier("submit"),
        OrderEvent(OrderEventKind.SUBMIT),
        at=AT,
        expected_revision=original.revision,
    )
    store.event(
        Identifier("first"),
        Identifier("lost-ack"),
        OrderEvent(OrderEventKind.SUBMIT_TIMEOUT),
        at=AT,
        expected_revision=submitted.revision,
    )
    with pytest.raises(IntentStoreError, match="unresolved"):
        admit(store, account, local="second")
    other, account = prepare(tmp_path / "legacy.sqlite3")
    legacy = other.register(Identifier("legacy"), command(), PROVENANCE, at=AT)
    cmd = command()
    assert cmd.tournament_id is not None
    account = SQLiteStateStore(tmp_path / "legacy.sqlite3").append_with_economic_history(
        "legacy-account",
        AccountSnapshot(AT, Decimal(100), (), (legacy.state,)),
        (seed(),),
        tournament_id=cmd.tournament_id.value,
        proof_scope="linked_one_side_purchase_budget",
    )
    with pytest.raises(IntentStoreError):
        admit(other, account, local="second")
    assert other.all() == (legacy,)


def test_failed_intent_insert_rolls_back_reservation(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TRIGGER fail_intent BEFORE INSERT ON order_intent_events "
            "BEGIN SELECT RAISE(ABORT,'synthetic'); END"
        )
    with pytest.raises(IntentStoreError):
        admit(store, account)
    assert store.all() == () and SQLiteStateStore(path).latest() == account


def test_caller_decimal_precision_cannot_change_admission(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        result = admit(store, account)
    assert result.cash_admission is not None and result.cash_admission.available_after == Decimal(
        "98.22"
    )


@pytest.mark.parametrize("full", [False, True])
def test_fills_replace_notional_holds_but_retain_unproved_fees(tmp_path: Path, full: bool) -> None:
    from susqali.domain.values import Quantity
    from susqali.execution.state_store import PositionRecord
    from susqali.risk.portfolio import ContractSide
    from tests.unit.test_purchase_ledger import EXCHANGE, MARKET, trade

    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    saved = admit(store, account)
    for event in (
        OrderEvent(OrderEventKind.SUBMIT),
        OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
        OrderEvent(
            OrderEventKind.FILL if full else OrderEventKind.PARTIAL_FILL,
            Quantity(4 if full else 3),
            fill_id=Identifier("1"),
        ),
    ):
        saved = store.event(
            Identifier("first"),
            Identifier("event-" + str(saved.revision)),
            event,
            at=AT,
            expected_revision=saved.revision,
        )
    size = Decimal(4 if full else 3)
    basis = size * Decimal(".42")
    cmd = command()
    assert cmd.tournament_id is not None
    after = SQLiteStateStore(path).append_with_economic_history(
        "fills-account",
        AccountSnapshot(
            AT,
            Decimal(100) - basis,
            (PositionRecord(EXCHANGE, MARKET, ContractSide.YES, size, basis),),
            (saved.state,),
        ),
        (seed(), replace(trade(), at=AT, quantity=size)),
        tournament_id=cmd.tournament_id.value,
        proof_scope="linked_one_side_purchase_budget",
    )
    following = admit(store, after, local="second")
    assert following.cash_admission is not None
    expected_hold = Decimal(".10") if full else Decimal(".52")
    assert following.cash_admission.available_before == Decimal(100) - basis - expected_hold
    assert following.cash_admission.gross_after == basis + expected_hold + Decimal("1.78")


def test_bracketed_probe_and_admission_share_database_without_losing_holds(tmp_path: Path) -> None:
    from susqali.app.account_probe import probe_account
    from tests.integration.test_seed_account_reconciliation import Opening

    path = tmp_path / "shared.sqlite3"
    intents = SQLiteIntentStore(path)
    state = SQLiteStateStore(path)
    result = probe_account(Opening(), economic=True, purchase_store=state, intent_store=intents)
    assert result["linked_purchase_budget_verified"] and result["account_reconciled"] is False
    account = state.latest()
    assert account is not None
    saved = admit(intents, account, at=account.snapshot.captured_at)
    result = probe_account(Opening(), economic=True, purchase_store=state, intent_store=intents)
    assert (
        result["linked_purchase_budget_verified"] and result["order_submission_available"] is False
    )
    current = state.latest()
    assert current is not None and current.snapshot.orders == (saved.state,)
    second = admit(intents, current, local="second", at=current.snapshot.captured_at)
    assert second.cash_admission is not None
    assert second.cash_admission.available_before == Decimal("99998.22")
