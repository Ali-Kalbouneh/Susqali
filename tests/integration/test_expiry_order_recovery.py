from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.http import expired_orders_url
from susqali.domain.values import Identifier
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.recovery import recover_known_order
from tests.contract.test_susq_account import UUID
from tests.contract.test_susq_account import page as history_page
from tests.contract.test_susq_order_reads import detail, wire
from tests.integration.test_durable_order_recovery import (
    CHECKED,
    LOCAL,
    PROVENANCE,
    T0,
    WitnessReader,
    command,
)

EXPIRATION = T0 + timedelta(seconds=6)


class Expired(WitnessReader):
    def __init__(self, fault: str = "") -> None:
        super().__init__()
        self.fault = fault
        self.expiry_reads = 0

    def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
        if kwargs.get("fills"):
            return super().get_order(*args, **kwargs)
        return PublicResponse(200, wire(dict(detail(), expirationDate=EXPIRATION.isoformat())))

    def get_expired_orders(
        self, tournament_id: str, exchange_id: str, *, cursor: str | None = None
    ) -> PublicResponse:
        assert tournament_id == UUID and exchange_id == "36"
        self.expiry_reads += 1
        row = dict(detail(), expirationDate=EXPIRATION.isoformat())
        if self.fault == "foreign":
            row["tournamentId"] = "00000000-0000-0000-0000-000000000000"
        if self.fault == "exchange":
            row["exchangeId"] = "37"
        if self.fault == "changed" and self.expiry_reads > 1:
            row["quantity"] = 2
        root = history_page([] if self.fault == "absent" else [row])
        if self.fault == "duplicate":
            root["data"] = [row, row]
        if self.fault == "coverage":
            root["coverage"]["complete"] = False
        root["coverage"]["projectedThroughSequence"] = (
            9 if self.fault == "old" else 11 if self.expiry_reads > 1 else 10
        )
        if self.fault == "regression" and self.expiry_reads > 1:
            root["coverage"]["projectedThroughSequence"] = 9
        return PublicResponse(503 if self.fault == "unavailable" else 200, wire(root))


def prepared(path: Path) -> SQLiteIntentStore:
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, replace(command(), expiration_at=EXPIRATION), PROVENANCE, at=T0)
    for index, event in enumerate(
        [
            OrderEvent(OrderEventKind.SUBMIT),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
        ],
        1,
    ):
        saved = store.event(
            LOCAL,
            Identifier(f"event-{index}"),
            event,
            at=T0 + timedelta(seconds=index),
            expected_revision=saved.revision,
        )
    return store


def test_explicit_expired_filter_and_complete_fills_recover_expired_even_when_open_flag_true(
    tmp_path: Path,
) -> None:
    path = tmp_path / "expiry.sqlite3"
    store = prepared(path)
    reader = Expired()
    result = recover_known_order(store, reader, LOCAL, Identifier("recover"), clock=lambda: CHECKED)
    assert result.intent.state.status is OrderStatus.EXPIRED
    assert (
        result.intent.state.filled_quantity.units == 3 and result.intent.expiry_witness is not None
    )
    assert reader.expiry_reads == 2 and not result.account_reconciled
    assert SQLiteIntentStore(path).latest(LOCAL) == result.intent


@pytest.mark.parametrize(
    "fault",
    [
        "foreign",
        "exchange",
        "changed",
        "absent",
        "duplicate",
        "coverage",
        "old",
        "regression",
        "unavailable",
    ],
)
def test_absent_or_conflicting_expired_membership_keeps_unknown(tmp_path: Path, fault: str) -> None:
    store = prepared(tmp_path / "unknown.sqlite3")
    result = recover_known_order(
        store, Expired(fault), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert (
        result.intent.state.status is OrderStatus.UNKNOWN and result.intent.expiry_witness is None
    )
    assert not result.order_submission_available


def test_expired_query_is_scoped_filtered_and_cursor_encoded() -> None:
    url = expired_orders_url(UUID, "36", "a&b")
    assert "status=expired" in url and "tournamentId=" + UUID in url and "exchangeId=36" in url
    assert url.endswith("cursor=a%26b")
    for args in [("bad", "36", None), (UUID, "../orders", None), (UUID, "36", "\n")]:
        with pytest.raises(ValueError):
            expired_orders_url(*args)


@pytest.mark.parametrize("fault", ["none", "cycle", "page_checkpoint", "page_budget"])
def test_expired_filter_pagination_is_complete_bounded_and_stable(
    tmp_path: Path, fault: str
) -> None:
    class Paged(Expired):
        def __init__(self) -> None:
            super().__init__()
            self.round = 0
            self.calls = 0

        def get_expired_orders(
            self, tournament_id: str, exchange_id: str, *, cursor: str | None = None
        ) -> PublicResponse:
            self.calls += 1
            if cursor is None:
                self.round += 1
            row = dict(detail(), expirationDate=EXPIRATION.isoformat())
            row["id"] = 1 if cursor and fault == "none" else self.calls + 2
            root = history_page([row])
            root["coverage"]["projectedThroughSequence"] = 10 + self.round - 1
            if fault == "page_checkpoint" and cursor:
                root["coverage"]["projectedThroughSequence"] += 1
            if cursor is None or fault != "none":
                root["pagination"].update(
                    hasMore=True, nextCursor=str(self.calls) if fault == "page_budget" else "next"
                )
            return PublicResponse(200, wire(root))

    store = prepared(tmp_path / "pages.sqlite3")
    reader = Paged()
    result = recover_known_order(store, reader, LOCAL, Identifier("recover"), clock=lambda: CHECKED)
    assert result.intent.state.status is (
        OrderStatus.EXPIRED if fault == "none" else OrderStatus.UNKNOWN
    )
    assert reader.calls == (
        4 if fault == "none" else 2 if fault in ("cycle", "page_checkpoint") else 50
    )


def test_expired_membership_cannot_alone_finish_recovery(tmp_path: Path) -> None:
    class Interrupted(Expired):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            if self.expiry_reads == 2:
                return PublicResponse(503, b"private error excluded")
            return super().get_order(*args, **kwargs)

    store = prepared(tmp_path / "interrupted.sqlite3")
    result = recover_known_order(
        store, Interrupted(), LOCAL, Identifier("recover"), clock=lambda: CHECKED
    )
    assert (
        result.intent.state.status is OrderStatus.UNKNOWN
        and result.intent.expiry_witness is not None
    )
    assert result.reason == "authoritative_order_witness_unavailable"


def test_expiry_read_budget_cannot_be_exceeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from susqali.adapters.susq.expiry import read_expiry_witness
    from susqali.adapters.susq.order_reads import read_order_witness
    from susqali.adapters.susq.readonly import SusqContractError

    reader = Expired()
    witness = read_order_witness(reader, order_id=1, tournament_id=UUID, clock=lambda: CHECKED)
    clock = iter([0, 31])
    monkeypatch.setattr("susqali.adapters.susq.expiry.time.monotonic", lambda: next(clock))
    with pytest.raises(SusqContractError, match="budget"):
        read_expiry_witness(reader, witness, clock=lambda: CHECKED)
    assert reader.expiry_reads == 0
