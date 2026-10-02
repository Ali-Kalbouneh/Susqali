from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.domain.values import Identifier
from susqali.execution.cash_admission import CashAdmissionError, assess_cash_admission
from susqali.execution.orders import OrderEvent, OrderEventKind
from susqali.execution.state_store import AccountSnapshot, PositionRecord, StoredSnapshot
from susqali.risk.portfolio import ContractSide
from tests.integration.test_atomic_cash_admission import AT, LIMITS, admit, prepare
from tests.integration.test_durable_order_recovery import command


@pytest.mark.parametrize(
    "existing,desired", [(ContractSide.YES, ContractSide.NO), (ContractSide.NO, ContractSide.YES)]
)
def test_opposite_inventory_cannot_enter_unsupported_netting_path(
    existing: ContractSide, desired: ContractSide
) -> None:
    cmd = replace(command(), side=desired)
    position = PositionRecord(
        cmd.exchange_id, Identifier("318"), existing, Decimal(1), Decimal(".5")
    )
    account = StoredSnapshot(1, "synthetic", AccountSnapshot(AT, Decimal(100), (position,), ()))
    with pytest.raises(CashAdmissionError, match="netting_unsupported"):
        assess_cash_admission(account, "a" * 64, (), cmd, LIMITS, Decimal(0), at=AT)
    empty = replace(position, quantity=Decimal(0), cost_basis=Decimal(0))
    account = replace(account, snapshot=replace(account.snapshot, positions=(empty,)))
    assert assess_cash_admission(account, "a" * 64, (), cmd, LIMITS, Decimal(0), at=AT)


def test_opposite_resting_order_is_not_allowed_to_net_new_fills(tmp_path: Path) -> None:
    store, account = prepare(tmp_path / "shared.sqlite3")
    saved = admit(store, account)
    saved = store.event(
        Identifier("first"),
        Identifier("submit"),
        OrderEvent(OrderEventKind.SUBMIT),
        at=AT,
        expected_revision=saved.revision,
    )
    saved = store.event(
        Identifier("first"),
        Identifier("ack"),
        OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
        at=AT,
        expected_revision=saved.revision,
    )
    account = replace(
        account, snapshot=replace(account.snapshot, orders=(saved.state,), captured_at=AT)
    )
    cmd = replace(command(), side=ContractSide.NO)
    with pytest.raises(CashAdmissionError, match="opposite_resting"):
        assess_cash_admission(account, "a" * 64, (saved,), cmd, LIMITS, Decimal(0), at=AT)
