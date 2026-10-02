from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.domain.values import Identifier
from susqali.execution.cash_admission import CashAdmissionError, CashAdmissionLimits
from susqali.execution.intent_store import IntentStoreError, SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore
from tests.integration.test_atomic_cash_admission import AT, LIMITS, admit, prepare
from tests.integration.test_durable_order_recovery import command
from tests.unit.test_purchase_ledger import seed


@pytest.mark.parametrize("acknowledged", [False, True])
def test_one_outstanding_limit_survives_restart_and_fresh_account(
    tmp_path: Path, acknowledged: bool
) -> None:
    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    original_account = account
    limits = replace(LIMITS, maximum_outstanding_orders=1)
    first = admit(store, account, limits=limits)
    if acknowledged:
        first = store.event(
            Identifier("first"),
            Identifier("send"),
            OrderEvent(OrderEventKind.SUBMIT),
            at=AT,
            expected_revision=first.revision,
        )
        first = store.event(
            Identifier("first"),
            Identifier("ack"),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            at=AT,
            expected_revision=first.revision,
        )
    cmd = command()
    assert cmd.tournament_id is not None
    account = SQLiteStateStore(path).append_with_economic_history(
        "fresh",
        AccountSnapshot(AT, Decimal(100), (), (first.state,)),
        (seed(),),
        tournament_id=cmd.tournament_id.value,
        proof_scope="linked_one_side_purchase_budget",
    )
    restarted = SQLiteIntentStore(path)
    assert restarted.all()[0].cash_admission == first.cash_admission
    with pytest.raises(IntentStoreError, match="intent_store_write_failed"):
        admit(restarted, account, local="second", limits=limits)
    assert len(restarted.all()) == 1
    assert admit(restarted, original_account, limits=limits) == first


def test_proved_rejection_releases_count_but_retains_conservative_cash_hold(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    store, account = prepare(path)
    limits = replace(LIMITS, maximum_outstanding_orders=1)
    first = admit(store, account, limits=limits)
    first = store.event(
        Identifier("first"),
        Identifier("rejected"),
        OrderEvent(OrderEventKind.REJECT),
        at=AT,
        expected_revision=first.revision,
    )
    cmd = command()
    assert cmd.tournament_id is not None
    account = SQLiteStateStore(path).append_with_economic_history(
        "fresh",
        AccountSnapshot(AT, Decimal(100), (), (first.state,)),
        (seed(),),
        tournament_id=cmd.tournament_id.value,
        proof_scope="linked_one_side_purchase_budget",
    )
    second = admit(SQLiteIntentStore(path), account, local="second", limits=limits)
    assert second.cash_admission is not None
    assert second.cash_admission.available_before == Decimal("98.22")


@pytest.mark.parametrize("value", [True, False, 0, -1, 10001, "1"])
def test_outstanding_limit_requires_a_bounded_integer(value: object) -> None:
    with pytest.raises(CashAdmissionError, match="limit_invalid"):
        CashAdmissionLimits(Decimal(100), Decimal(1000), Decimal(99000), value)  # type: ignore[arg-type]
