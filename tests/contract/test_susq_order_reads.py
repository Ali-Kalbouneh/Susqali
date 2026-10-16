from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.http import TournamentReadTransport, order_read_url
from susqali.adapters.susq.order_reads import (
    parse_order_detail,
    parse_order_fills,
    read_order_witness,
)
from susqali.adapters.susq.readonly import SusqContractError
from susqali.operations.secrets import ApiCredential
from susqali.storage.source import exact_json
from tests.contract.test_susq_account import NOW, UUID, order
from tests.unit.test_tournament_transport import Reply


def detail() -> dict[str, Any]:
    row = order()
    row.update(id=1, exchangeId="36", quantity=1, priceLimit=Decimal(".42"), open=True)
    return row


def page(*, side: str = "yes", cursor: str | None = None) -> dict[str, Any]:
    return {
        "orderId": 1,
        "exchangeId": "36",
        "tournamentId": UUID,
        "data": [
            {
                "id": 1,
                "price": Decimal(".42"),
                "quantity": 3 if side == "yes" else -3,
                "side": side,
                "filledAt": NOW,
            }
        ],
        "pagination": {"limit": 200, "hasMore": cursor is not None, "nextCursor": cursor},
        "coverage": {"complete": True, "projectedThroughSequence": 10},
        "totalQuantityFilled": 3 if side == "yes" else -3,
        "avgFillPrice": Decimal(".42"),
    }


def wire(data: dict[str, Any]) -> bytes:
    return exact_json(data).encode()


class Reader:
    def __init__(
        self, pages: list[dict[str, Any]], *, changed: bool = False, status: int = 200
    ) -> None:
        self.pages = pages
        self.changed = changed
        self.status = status
        self.details = 0
        self.page_reads = 0

    def get_order(
        self, order_id: int, *, fills: bool = False, cursor: str | None = None
    ) -> PublicResponse:
        assert order_id == 1
        if not fills:
            self.details += 1
            row = detail()
            row["side"] = self.pages[0]["data"][0]["side"] if self.pages[0]["data"] else "yes"
            if self.changed and self.details > 1:
                row["open"] = False
            return PublicResponse(self.status, wire(row))
        self.page_reads += 1
        index = int(cursor) if cursor else 0
        return PublicResponse(200, wire(self.pages[index]))


@pytest.mark.parametrize("side", ["yes", "no"])
def test_whole_order_totals_do_not_reconstruct_original_submitted_quantity(side: str) -> None:
    row = page(side=side)
    result = read_order_witness(Reader([row]), order_id=1, tournament_id=UUID)
    assert result.order.reported_quantity == 1
    assert result.signed_total.copy_abs() == 3
    expected = Decimal(".42") if side == "yes" else Decimal(".58")
    assert result.fills[0].side == side and result.average_price == expected
    assert result.fills[0].price == expected
    # A repr=False private DTO uses the object representation, which can contain
    # arbitrary hexadecimal digits in its memory address. Inspect the complete
    # representation contract rather than matching a two-digit account value.
    assert repr(result) == object.__repr__(result)


def test_complete_paginated_totals_and_progressing_repeated_checkpoint() -> None:
    first, second = page(cursor="1"), page()
    first["data"][0]["quantity"] = second["data"][0]["quantity"] = 1
    second["data"][0]["id"] = 2
    first["totalQuantityFilled"] = second["totalQuantityFilled"] = 2

    class Progress(Reader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            result = super().get_order(*args, **kwargs)
            if kwargs.get("fills") and self.page_reads == 3:
                copy = deepcopy(first)
                copy["coverage"]["projectedThroughSequence"] = 11
                return PublicResponse(200, wire(copy))
            return result

    result = read_order_witness(Progress([first, second]), order_id=1, tournament_id=UUID)
    assert len(result.fills) == 2 and result.projection_sequence == 11


@pytest.mark.parametrize("status", [403, 404, 429, 502, 503])
def test_missing_or_unavailable_order_is_not_terminal_evidence(status: int) -> None:
    with pytest.raises(SusqContractError, match="order_read_unavailable"):
        read_order_witness(Reader([page()], status=status), order_id=1, tournament_id=UUID)


@pytest.mark.parametrize(
    "fault",
    [
        "scope",
        "identity",
        "fields",
        "sign",
        "duplicate",
        "coverage",
        "checkpoint",
        "cursor",
        "average",
        "zero",
        "limit",
    ],
)
def test_malformed_or_incomplete_order_fill_pages_fail_closed(fault: str) -> None:
    row = page()
    if fault == "scope":
        row["tournamentId"] = None
    elif fault == "identity":
        row["orderId"] = 2
    elif fault == "fields":
        row["privateDisplay"] = "private"
    elif fault == "sign":
        row["data"][0]["quantity"] = -3
    elif fault == "duplicate":
        row["data"] *= 2
    elif fault == "coverage":
        row["coverage"]["complete"] = False
    elif fault == "checkpoint":
        row["coverage"]["projectedThroughSequence"] = None
    elif fault == "cursor":
        row["pagination"]["nextCursor"] = "x"
    elif fault == "average":
        row["avgFillPrice"] = None
    elif fault == "zero":
        row["totalQuantityFilled"] = 0
    elif fault == "limit":
        row["pagination"]["limit"] = 0
    with pytest.raises(SusqContractError):
        parse_order_fills(wire(row), order_id=1, tournament_id=UUID)


@pytest.mark.parametrize(
    "fault",
    [
        "total",
        "average",
        "nullprice",
        "exchange",
        "time",
        "repeat",
        "changed",
        "cycle",
        "duplicates",
        "pagecheckpoint",
    ],
)
def test_inconsistent_lifecycle_witness_cannot_be_used(fault: str) -> None:
    row = page()
    pages = [row]
    if fault == "total":
        row["totalQuantityFilled"] = 4
    elif fault == "average":
        row["avgFillPrice"] = Decimal(".43")
    elif fault == "nullprice":
        row["data"][0]["price"] = None
    elif fault == "exchange":
        row["exchangeId"] = "37"
    elif fault == "time":
        row["data"][0]["filledAt"] = "2025-01-01T00:00:00Z"
    elif fault in ("cycle", "duplicates", "pagecheckpoint"):
        row["pagination"].update(hasMore=True, nextCursor="1")
        second = deepcopy(row)
        if fault != "duplicates":
            second["data"][0]["id"] = 2
        if fault == "pagecheckpoint":
            second["coverage"]["projectedThroughSequence"] = 11
        pages.append(second)

    class Changed(Reader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            result = super().get_order(*args, **kwargs)
            if fault == "repeat" and kwargs.get("fills") and self.page_reads == 2:
                copy = deepcopy(row)
                copy["totalQuantityFilled"] = 4
                return PublicResponse(200, wire(copy))
            return result

    with pytest.raises(SusqContractError):
        read_order_witness(
            Changed(pages, changed=fault == "changed"), order_id=1, tournament_id=UUID
        )


def test_empty_fills_have_null_average_and_zero_total() -> None:
    row = page()
    row.update(data=[], totalQuantityFilled=0, avgFillPrice=None)
    result = read_order_witness(Reader([row]), order_id=1, tournament_id=UUID)
    assert not result.fills and result.signed_total == 0


@pytest.mark.parametrize("scope", [None, "00000000-0000-0000-0000-000000000000"])
def test_order_detail_requires_exact_scope(scope: str | None) -> None:
    row = detail()
    row["tournamentId"] = scope
    with pytest.raises(SusqContractError):
        parse_order_detail(wire(row), order_id=1, tournament_id=UUID)


def test_read_transport_only_issues_get_and_encodes_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def opened(request: Any, *, timeout: int) -> Reply:
        assert request.get_method() == "GET" and request.data is None
        calls.append(request.full_url)
        return Reply(b"{}")

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=opened))
    transport = TournamentReadTransport(ApiCredential("synthetic-order-read"))
    transport.get_order(1)
    transport.get_order(1, fills=True, cursor="a&b")
    assert calls[0].endswith("/orders/1") and calls[1].endswith("/fills?limit=200&cursor=a%26b")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"order_id": True},
        {"order_id": 0},
        {"order_id": -1},
        {"order_id": 1, "cursor": "x"},
        {"order_id": 1, "fills": True, "cursor": "\n"},
        {"order_id": "../orders"},
    ],
)
def test_order_urls_reject_invalid_paths_before_transport(kwargs: dict[str, Any]) -> None:
    with pytest.raises(PublicReadError):
        order_read_url(**kwargs)


def test_read_time_budget_fails_before_next_page(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([0, 31])
    monkeypatch.setattr("susqali.adapters.susq.order_reads.time.monotonic", lambda: next(clock))
    reader = Reader([page()])
    with pytest.raises(SusqContractError, match="order_read_not_stable"):
        read_order_witness(reader, order_id=1, tournament_id=UUID)
    assert reader.details == 1 and reader.page_reads == 0


def test_unbounded_pagination_fails_closed() -> None:
    class Endless(Reader):
        def get_order(self, *args: Any, **kwargs: Any) -> PublicResponse:
            if not kwargs.get("fills"):
                return super().get_order(*args, **kwargs)
            self.page_reads += 1
            row = page(cursor=str(self.page_reads))
            row["data"][0]["id"] = self.page_reads
            return PublicResponse(200, wire(row))

    reader = Endless([page()])
    with pytest.raises(SusqContractError, match="order_fill_page_budget_exceeded"):
        read_order_witness(reader, order_id=1, tournament_id=UUID)
    assert reader.page_reads == 50


def test_invalid_scope_cannot_read_order() -> None:
    reader = Reader([page()])
    with pytest.raises(SusqContractError):
        read_order_witness(reader, order_id=1, tournament_id="invalid")
    assert reader.details == reader.page_reads == 0


def test_current_order_terminal_metadata_preserves_legacy_normalized_witness() -> None:
    legacy = detail()
    legacy.update(open=False, quantity=3)
    current = dict(legacy, terminalReasonCode=None, quantityFilled=3)
    expected = parse_order_detail(wire(legacy), order_id=1, tournament_id=UUID)
    assert parse_order_detail(wire(current), order_id=1, tournament_id=UUID) == expected


@pytest.mark.parametrize(
    "changes",
    [
        {"quantityFilled": -1},
        {"quantityFilled": 4},
        {"quantityFilled": True},
        {"terminalReasonCode": 7},
        {"terminalReasonCode": ""},
        {"open": True, "quantityFilled": 1},
        {"open": True, "quantityFilled": None, "terminalReasonCode": "Expired"},
    ],
)
def test_current_order_terminal_metadata_rejects_inconsistent_values(
    changes: dict[str, Any],
) -> None:
    row = dict(detail(), open=False, quantity=3, terminalReasonCode=None, quantityFilled=3)
    row.update(changes)
    with pytest.raises(SusqContractError):
        parse_order_detail(wire(row), order_id=1, tournament_id=UUID)
