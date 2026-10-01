from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.values import Identifier, Quantity
from susqali.execution.orders import (
    OrderEvent,
    OrderEventKind,
    OrderFill,
    OrderState,
    OrderStateError,
    OrderStatus,
    VenueOrderSnapshot,
    reconcile_order,
    transition_order,
)
from susqali.execution.state_store import SQLiteStateStore, _payload
from susqali.simulation.runner import BotReplayResult
from tests.unit.test_state_store import sample_snapshot


@given(
    requested=st.integers(min_value=1, max_value=2147483647),
    fraction=st.integers(min_value=1, max_value=100),
)
def test_admission_preserves_original_command_and_bounds_terminal_fill(
    requested: int, fraction: int
) -> None:
    accepted = max(1, requested * fraction // 100)
    state = OrderState(
        Identifier("local"),
        Quantity(requested),
        OrderStatus.UNKNOWN,
        venue_order_id=Identifier("1"),
        accepted_quantity=Quantity(accepted),
    )
    snapshot = VenueOrderSnapshot(
        state.order_id,
        True,
        OrderStatus.FILLED,
        Quantity(accepted),
        Identifier("1"),
        (OrderFill(Identifier("fill"), Quantity(accepted)),),
    )
    recovered = reconcile_order(state, snapshot)
    assert (
        recovered.requested_quantity.units == requested
        and recovered.executable_quantity.units == accepted
    )
    assert recovered.filled_quantity.units == accepted
    if accepted < requested:
        with pytest.raises(OrderStateError):
            replace(
                recovered,
                filled_quantity=Quantity(requested),
                fills=(OrderFill(Identifier("fill"), Quantity(requested)),),
            )


@pytest.mark.parametrize("accepted", [Quantity(0), Quantity(5), True, 3])
def test_invalid_admission_cannot_change_execution_bound(accepted: Any) -> None:
    with pytest.raises(OrderStateError):
        OrderState(Identifier("local"), Quantity(4), accepted_quantity=accepted)


def test_fill_transition_and_snapshot_recovery_use_verified_admission(tmp_path: Path) -> None:
    state = OrderState(
        Identifier("local"),
        Quantity(4),
        OrderStatus.ACKNOWLEDGED,
        venue_order_id=Identifier("1"),
        accepted_quantity=Quantity(3),
    )
    filled = transition_order(
        state, OrderEvent(OrderEventKind.FILL, Quantity(3), fill_id=Identifier("fill"))
    )
    assert filled.status is OrderStatus.FILLED and filled.requested_quantity.units == 4
    snapshot = replace(sample_snapshot(), orders=(filled,))
    saved = SQLiteStateStore(tmp_path / "state.sqlite3").append("admitted", snapshot)
    assert SQLiteStateStore(tmp_path / "state.sqlite3").latest() == saved


def test_legacy_format_is_preserved_and_admission_changes_digest() -> None:
    original = sample_snapshot()
    assert b'"accepted"' not in _payload(original)
    admitted = replace(
        original, orders=(replace(original.orders[0], accepted_quantity=Quantity(3)),)
    )
    assert b'"accepted":3' in _payload(admitted)
    result = BotReplayResult(
        "a" * 64,
        "b" * 64,
        (),
        ((Identifier("snapshot"), original),),
        0,
        Decimal(100),
        None,
        Decimal(0),
    )
    changed = replace(result, snapshots=((Identifier("snapshot"), admitted),))
    assert result.digest() != changed.digest()
