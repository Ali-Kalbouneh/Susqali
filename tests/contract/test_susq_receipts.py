from decimal import Decimal, Inexact, localcontext
from typing import Any

import pytest

from susqali.adapters.susq.readonly import SusqContractError
from susqali.adapters.susq.receipts import (
    parse_cancellation_receipt,
    parse_placement_receipt,
    placement_request_digest,
)
from susqali.storage.source import exact_json
from tests.contract.test_susq_account import UUID
from tests.integration.test_durable_order_recovery import CHECKED, T0, command


def response(**changes: Any) -> dict[str, Any]:
    row = {
        "orderId": 1,
        "exchangeId": "36",
        "open": True,
        "remainingQuantity": 1,
        "action": "buy",
        "side": "yes",
        "price": Decimal(".42"),
        "quantity": 4,
        "terminalReasonCode": None,
        "quantityTraded": 3,
        "totalCost": Decimal("1.26"),
        "fillPrice": Decimal(".42"),
        "all": None,
    }
    row.update(changes)
    return row


def test_placement_is_bound_to_original_request_and_preserves_only_normalized_evidence() -> None:
    digest = placement_request_digest(command(), prepared_at=T0)
    receipt = parse_placement_receipt(
        exact_json(response()).encode(),
        command(),
        prepared_at=T0,
        request_sha256=digest,
        received_at=CHECKED,
    )
    assert receipt.order_id == 1 and receipt.admitted_quantity == 4
    assert receipt.request_sha256 == digest and "1.26" not in repr(receipt)
    assert len(receipt.response_sha256) == 64


@pytest.mark.parametrize(
    "changes",
    [
        {"orderId": None},
        {"orderId": True},
        {"exchangeId": "37"},
        {"action": "sell"},
        {"side": "no"},
        {"price": Decimal(".425")},
        {"quantity": 0},
        {"quantity": 5},
        {"quantity": True},
        {"remainingQuantity": -1},
        {"remainingQuantity": 2},
        {"quantityTraded": 5},
        {"fillPrice": None},
        {"totalCost": -1},
        {"open": 1},
        {"all": {}},
        {"terminalReasonCode": "unknown"},
        {"terminalReasonCode": "SelfTradePrevented"},
        {"privateMessage": "do not retain"},
    ],
)
def test_malformed_or_unsupported_placement_receipts_fail_closed(changes: dict[str, Any]) -> None:
    with pytest.raises(SusqContractError):
        parse_placement_receipt(
            exact_json(response(**changes)).encode(),
            command(),
            prepared_at=T0,
            request_sha256=placement_request_digest(command(), prepared_at=T0),
            received_at=CHECKED,
        )


def test_changed_request_digest_cannot_restore_identity() -> None:
    with pytest.raises(SusqContractError):
        parse_placement_receipt(
            exact_json(response()).encode(),
            command(),
            prepared_at=T0,
            request_sha256="0" * 64,
            received_at=CHECKED,
        )


def test_cancellation_receipt_discards_private_message_and_requires_exact_scope() -> None:
    raw = {"orderId": 1, "tournamentId": UUID, "message": "private display account content"}
    receipt = parse_cancellation_receipt(
        exact_json(raw).encode(), order_id=1, tournament_id=UUID, received_at=CHECKED
    )
    assert "private" not in repr(receipt)
    for changes in (
        {"orderId": 2},
        {"tournamentId": None},
        {"message": None},
        {"extra": "private"},
    ):
        with pytest.raises(SusqContractError):
            parse_cancellation_receipt(
                exact_json(dict(raw, **changes)).encode(),
                order_id=1,
                tournament_id=UUID,
                received_at=CHECKED,
            )


def test_receipt_arithmetic_ignores_ambient_decimal_precision() -> None:
    with localcontext() as context:
        context.prec = 1
        context.traps[Inexact] = True
        receipt = parse_placement_receipt(
            exact_json(response()).encode(),
            command(),
            prepared_at=T0,
            request_sha256=placement_request_digest(command(), prepared_at=T0),
            received_at=CHECKED,
        )
    assert receipt.admitted_quantity == 4
