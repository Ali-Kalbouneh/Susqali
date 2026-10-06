import json
from decimal import Decimal
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.account import ReadFill, ReadOrder, parse_cash, parse_history
from susqali.adapters.susq.http import TournamentEndpoint, tournament_url
from susqali.adapters.susq.readonly import SusqContractError
from susqali.app.account_probe import probe_account
from susqali.app.cli import main
from susqali.operations.secrets import ApiCredential

UUID = "550e8400-e29b-41d4-a716-446655440000"
SLUG = "midterm-elections"
NOW = "2026-10-01T12:00:00Z"


def cash() -> dict[str, Any]:
    return dict(
        id=UUID,
        slug=SLUG,
        name="synthetic",
        description=None,
        status="active",
        startDate=None,
        endDate=None,
        initialBalance=100000,
        currencyName="points",
        memberCount=1,
        marketCount=1,
        myBalance=100000,
        isPendingEnrolment=False,
    )


def page(rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "data": rows or [],
        "pagination": {"limit": 200, "hasMore": False, "nextCursor": None},
        "coverage": {"complete": True, "projectedThroughSequence": 1},
    }


def order() -> dict[str, Any]:
    return dict(
        id=1,
        exchangeId="36",
        side="yes",
        action="buy",
        quantity=2.5,
        priceLimit=0.42,
        open=True,
        createdAt=NOW,
        expirationDate=None,
        tournamentId=UUID,
    )


def fill() -> dict[str, Any]:
    return dict(
        id=2,
        orderId=1,
        exchangeId="36",
        marketId="318",
        price=0.42,
        quantity=-1.25,
        side="no",
        filledAt=NOW,
    )


def encoded(value: object) -> bytes:
    return json.dumps(value).encode()


def test_exact_account_projection_and_hidden_representation() -> None:
    value = parse_cash(encoded(cash()), SLUG)
    assert value.cash == 100000 and value.active_member and "100000" not in repr(value)
    orders = parse_history(encoded(page([order()])), "orders")
    item = orders.rows[0]
    assert isinstance(item, ReadOrder) and item.reported_quantity == Decimal("2.5")
    assert item.price == Decimal("0.42") and item.expires_at is None
    filled = parse_history(encoded(page([fill()])), "fills").rows[0]
    assert isinstance(filled, ReadFill) and filled.signed_quantity == Decimal("-1.25")
    assert filled.price == Decimal("0.58")
    assert "1.25" not in repr(filled)
    raw = fill()
    raw["orderId"] = None
    raw["price"] = None
    assert parse_history(encoded(page([raw])), "fills").rows[0].price is None
    raw_order = order()
    raw_order["expirationDate"] = NOW
    assert parse_history(encoded(page([raw_order])), "orders").rows[0].expires_at is not None  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "field,value",
    [
        ("slug", "other"),
        ("id", "bad"),
        ("myBalance", True),
        ("isPendingEnrolment", 1),
        ("initialBalance", -1),
    ],
)
def test_cash_bad_scope_and_numbers(field: str, value: object) -> None:
    raw = cash()
    raw[field] = value
    with pytest.raises(SusqContractError):
        parse_cash(encoded(raw), SLUG)
    raw["unknown"] = "discard nothing silently"
    with pytest.raises(SusqContractError):
        parse_cash(encoded(raw), SLUG)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", True),
        ("quantity", 0),
        ("quantity", -1),
        ("side", "other"),
        ("action", "other"),
        ("open", 1),
        ("createdAt", "2026-10-01T12:00:00"),
        ("priceLimit", 2),
    ],
)
def test_orders_fail_closed(field: str, value: object) -> None:
    raw = order()
    raw[field] = value
    with pytest.raises(SusqContractError):
        parse_history(encoded(page([raw])), "orders")


@pytest.mark.parametrize("scope", [None, "00000000-0000-0000-0000-000000000000", "invalid", True])
def test_account_order_scope_must_match_requested_tournament(scope: object) -> None:
    raw = order()
    raw["tournamentId"] = scope
    with pytest.raises(SusqContractError):
        parse_history(encoded(page([raw])), "orders", expected_tournament_id=UUID)


def test_order_scope_and_reported_remainder_are_not_submission_quantity() -> None:
    raw = order()
    raw["quantity"] = 1.5
    row = parse_history(encoded(page([raw])), "orders", expected_tournament_id=UUID).rows[0]
    assert row.reported_quantity == Decimal("1.5") and row.tournament_id == UUID  # type: ignore[union-attr]
    assert not hasattr(row, "requested_quantity")
    del raw["tournamentId"]
    with pytest.raises(SusqContractError):
        parse_history(encoded(page([raw])), "orders", expected_tournament_id=UUID)


@pytest.mark.parametrize(
    "field,value", [("id", 0), ("side", "yes"), ("quantity", 0), ("filledAt", "bad"), ("price", -1)]
)
def test_fills_fail_closed(field: str, value: object) -> None:
    raw = fill()
    raw[field] = value
    with pytest.raises(SusqContractError):
        parse_history(encoded(page([raw])), "fills")


def test_history_pagination_coverage_and_schema_fail_closed() -> None:
    bad: list[dict[str, Any]] = [page([order(), order()])]
    for field, value in [("limit", 0), ("limit", True), ("hasMore", 1), ("nextCursor", "")]:
        raw = page()
        raw["pagination"][field] = value
        bad.append(raw)
    for value in (None, True, -1):
        raw = page()
        raw["coverage"]["projectedThroughSequence"] = value
        if value is None:
            assert parse_history(encoded(raw), "orders").projection_sequence is None
        else:
            bad.append(raw)
    raw = page()
    raw["coverage"]["complete"] = 1
    bad.append(raw)
    raw = page()
    raw["data"] = [order()] * 201
    bad.append(raw)
    raw = page()
    raw["pagination"]["hasMore"] = True
    bad.append(raw)
    raw = page([order()])
    raw["data"][0]["unknown"] = 1
    bad.append(raw)
    raw = page([fill()])
    raw["data"][0]["unknown"] = 1
    with pytest.raises(SusqContractError):
        parse_history(encoded(raw), "fills")
    for raw in bad:
        with pytest.raises(SusqContractError):
            parse_history(encoded(raw), "orders")
    raw = page()
    del raw["coverage"]
    assert not parse_history(encoded(raw), "orders").coverage_complete


class Reader:
    def __init__(self, *, fault: str = "") -> None:
        self.fault = fault
        self.calls = 0

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        self.calls += 1
        if self.fault == "http":
            return PublicResponse(403, b"sensitive error fixture")
        if endpoint is TournamentEndpoint.INFO:
            raw = cash()
            if self.fault == "cash_changed" and self.calls > 1:
                raw["myBalance"] -= 1
            return PublicResponse(200, encoded(raw))
        if endpoint is TournamentEndpoint.POSITIONS:
            return PublicResponse(
                200,
                encoded(
                    {
                        "positions": [],
                        "summary": {
                            "totalMarketValue": 0,
                            "totalCostBasis": 0,
                            "totalUnrealizedPnl": 0,
                        },
                    }
                ),
            )
        raw = page()
        assert (
            (tournament_id == UUID)
            if endpoint is TournamentEndpoint.ORDERS
            else tournament_id is None
        )
        if self.fault == "missing_coverage":
            del raw["coverage"]
        if self.fault in ("cursor_cycle", "sequence_changed"):
            raw["pagination"].update(hasMore=True, nextCursor="same")
        if self.fault == "sequence_changed" and cursor:
            raw["coverage"]["projectedThroughSequence"] = 2
        if self.fault == "duplicate_id":
            raw["data"] = [order()] if endpoint is TournamentEndpoint.ORDERS else [fill()]
            if cursor is None:
                raw["pagination"].update(hasMore=True, nextCursor="next")
        return PublicResponse(200, encoded(raw))


def test_bracketed_flat_probe_and_cli_output_minimization(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result = probe_account(Reader())
    assert result["flat_seed_account_verified"] and not result["account_reconciled"]
    assert not probe_account(Reader(fault="cash_changed"))["stable_bracketed_reads"]
    monkeypatch.setattr(
        "susqali.app.cli.load_aws_api_credential", lambda **_: ApiCredential("test")
    )
    monkeypatch.setattr("susqali.app.cli.TournamentReadTransport", lambda _: Reader())
    assert main(["probe-account"]) == 0
    output = capsys.readouterr().out
    assert UUID not in output and "myBalance" not in output


@pytest.mark.parametrize(
    "fault", ["http", "missing_coverage", "cursor_cycle", "sequence_changed", "duplicate_id"]
)
def test_account_probe_incomplete_read_is_rejected(fault: str) -> None:
    with pytest.raises((PublicReadError, SusqContractError)):
        probe_account(Reader(fault=fault))


def test_history_routes_require_scope_and_escape_cursor() -> None:
    assert "tournamentId=" + UUID in tournament_url(
        TournamentEndpoint.ORDERS, SLUG, tournament_id=UUID
    )
    assert "cursor=a%26b" in tournament_url(TournamentEndpoint.FILLS, SLUG, cursor="a&b")
    assert tournament_url(TournamentEndpoint.INFO, SLUG).endswith("/" + SLUG)
    for endpoint, kwargs in [
        (TournamentEndpoint.ORDERS, {}),
        (TournamentEndpoint.ORDERS, {"tournament_id": "bad"}),
        (TournamentEndpoint.FILLS, {"tournament_id": UUID}),
        (TournamentEndpoint.FILLS, {"cursor": "\n"}),
        (TournamentEndpoint.INFO, {"cursor": "unexpected"}),
        (TournamentEndpoint.FILLS, {"market_id": "1"}),
    ]:
        with pytest.raises(PublicReadError):
            tournament_url(endpoint, SLUG, **kwargs)


@pytest.mark.parametrize("mode", ["engine_progress", "regression", "new_order", "new_fill"])
def test_engine_progress_is_distinct_from_account_changes(mode: str) -> None:
    class Advancing(Reader):
        def __init__(self) -> None:
            super().__init__()
            self.histories: dict[TournamentEndpoint, int] = {}

        def get(
            self,
            endpoint: TournamentEndpoint,
            slug: str,
            market_id: str | None = None,
            *,
            tournament_id: str | None = None,
            cursor: str | None = None,
        ) -> PublicResponse:
            if endpoint in (TournamentEndpoint.ORDERS, TournamentEndpoint.FILLS):
                index = self.histories.get(endpoint, 0)
                self.histories[endpoint] = index + 1
                raw = page()
                initial = 10 if endpoint is TournamentEndpoint.ORDERS else 11
                raw["coverage"]["projectedThroughSequence"] = initial + index * (
                    -1 if mode == "regression" else 2
                )
                if index == 1 and mode == "new_order" and endpoint is TournamentEndpoint.ORDERS:
                    raw["data"] = [order()]
                if index == 1 and mode == "new_fill" and endpoint is TournamentEndpoint.FILLS:
                    raw["data"] = [fill()]
                return PublicResponse(200, encoded(raw))
            return super().get(
                endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor
            )

    result = probe_account(Advancing(), parallel=True)
    assert result["stable_bracketed_reads"] is (mode == "engine_progress")
    assert result["flat_seed_account_verified"] is (mode == "engine_progress")
    assert result["account_reconciled"] is False
    projection = result["projection_observation"]
    checks = result["checks"]
    assert isinstance(projection, dict) and isinstance(checks, dict)
    assert projection["shared_first_round_checkpoint"] is False
    assert checks["history_checkpoints_nondecreasing"] is (mode != "regression")
