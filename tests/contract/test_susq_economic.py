import json
from decimal import Decimal
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.economic import parse_collateral, parse_economic
from susqali.adapters.susq.http import TournamentEndpoint, tournament_url
from susqali.adapters.susq.readonly import SusqContractError
from susqali.app.account_probe import _economic_history, probe_account
from tests.contract.test_susq_account import NOW, SLUG, UUID, Reader, encoded


def transaction() -> dict[str, Any]:
    return dict(
        event_id="synthetic-event",
        event_type="fee",
        createdAt=NOW,
        price=None,
        quantity=0,
        exchangeId=None,
        marketId=None,
        settlementOption=None,
        currentPrice=None,
        marketTitle="Account Activity",
        marketImage=None,
        orderType=None,
        contractType=None,
        description=None,
        amount=-0.123456789,
        transactionType="FEE",
        outstandingAdvanceAfter=None,
        componentId=None,
        reason=None,
        tournamentId=UUID,
    )


def page(rows: list[dict[str, Any]] | None = None, cursor: str | None = None) -> dict[str, Any]:
    return {
        "data": rows or [],
        "pagination": {"limit": 200, "hasMore": cursor is not None, "nextCursor": cursor},
        "coverage": {"complete": True},
    }


def component() -> dict[str, Any]:
    return dict(
        profileId=UUID,
        tournamentId=UUID,
        outstandingAdvance=0.123456789,
        componentId="36-37",
        coveredExchangeIds=[36, 37],
        relationshipIds=[UUID],
        guaranteedPayoutFloor=1,
        diagnostic=None,
    )


def test_exact_economic_witness_and_explicit_scoped_read_urls() -> None:
    p = parse_economic(encoded(page([transaction()])), UUID)
    assert p.entries[0].amount == Decimal("-0.123456789")
    assert "synthetic-event" not in repr(p.entries[0])
    row = transaction()
    row.update(
        event_type="trade",
        quantity=-1.5,
        price=0.42,
        amount=None,
        orderType="BUY",
        outstandingAdvanceAfter=0,
    )
    assert parse_economic(encoded(page([row])), UUID).entries[0].price == Decimal("0.42")
    assert parse_collateral(encoded({"data": [component()]}), UUID) == (
        ("36-37", Decimal("0.123456789")),
    )
    assert "/portfolio/transactions?limit=200&cursor=a%2Fb" in tournament_url(
        TournamentEndpoint.TRANSACTIONS, SLUG, cursor="a/b"
    )
    assert tournament_url(TournamentEndpoint.COLLATERAL, SLUG, tournament_id=UUID).endswith(
        "portfolio/collateral?tournamentId=" + UUID
    )
    for kwargs in (
        {},
        {"tournament_id": "bad"},
        {"tournament_id": UUID, "cursor": "x"},
        {"tournament_id": UUID, "market_id": "318"},
    ):
        with pytest.raises(PublicReadError):
            tournament_url(TournamentEndpoint.COLLATERAL, SLUG, **kwargs)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tournamentId", "other"),
        ("event_type", "unknown"),
        ("orderType", "LIMIT"),
        ("quantity", True),
        ("price", 1.1),
        ("amount", "NaN"),
        ("event_id", "x" * 257),
        ("outstandingAdvanceAfter", -1),
        ("createdAt", "invalid"),
    ],
)
def test_economic_invalid_scopes_and_numbers(field: str, value: object) -> None:
    row = transaction()
    row[field] = value
    with pytest.raises(SusqContractError):
        parse_economic(encoded(page([row])), UUID)


def test_economic_missing_coverage_pagination_and_duplicate_evidence() -> None:
    bad = []
    raw = page()
    raw["coverage"]["complete"] = False
    bad.append(raw)
    raw = page()
    raw["coverage"]["unexpected"] = 1
    bad.append(raw)
    raw = page()
    raw["pagination"]["limit"] = True
    bad.append(raw)
    raw = page()
    raw["pagination"]["hasMore"] = True
    bad.append(raw)
    raw = page()
    raw["pagination"]["nextCursor"] = ""
    bad.append(raw)
    raw = page()
    raw["data"] = {}
    bad.append(raw)
    raw = page()
    del raw["coverage"]
    bad.append(raw)
    raw = page([transaction()] * 201)
    bad.append(raw)
    raw = page([transaction()] * 2)
    bad.append(raw)
    raw = page([transaction()])
    raw["data"][0]["unknown"] = 1
    bad.append(raw)
    for raw in bad:
        with pytest.raises(SusqContractError):
            parse_economic(encoded(raw), UUID)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tournamentId", "other"),
        ("profileId", "bad"),
        ("outstandingAdvance", True),
        ("outstandingAdvance", -1),
        ("componentId", "x" * 257),
        ("coveredExchangeIds", [True]),
        ("coveredExchangeIds", [36, 36]),
        ("relationshipIds", ["bad"]),
        ("diagnostic", 1),
        ("guaranteedPayoutFloor", -1),
        ("coveredExchangeIds", None),
        ("relationshipIds", None),
    ],
)
def test_collateral_rejects_malformed_or_wrong_scope(field: str, value: object) -> None:
    row = component()
    row[field] = value
    with pytest.raises(SusqContractError):
        parse_collateral(encoded({"data": [row]}), UUID)


def test_collateral_duplicate_components_and_shape() -> None:
    examples: tuple[dict[str, Any], ...] = (
        {"data": [component(), component()]},
        {"data": {}},
        {"unknown": []},
    )
    for raw in examples:
        with pytest.raises(SusqContractError):
            parse_collateral(encoded(raw), UUID)


class EconomicReader(Reader):
    def __init__(self, *, changing: bool = False, nonempty: bool = False) -> None:
        super().__init__()
        self.changing = changing
        self.nonempty = nonempty
        self.economic_reads = 0

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        if endpoint is TournamentEndpoint.TRANSACTIONS:
            self.economic_reads += 1
            rows = (
                [transaction()]
                if self.nonempty or (self.changing and self.economic_reads > 1)
                else []
            )
            return PublicResponse(200, encoded(page(rows)))
        if endpoint is TournamentEndpoint.COLLATERAL:
            assert tournament_id == UUID
            return PublicResponse(200, encoded({"data": []}))
        return super().get(endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor)


def test_bracketed_economic_witness_keeps_trading_disabled() -> None:
    clean = probe_account(EconomicReader(), economic=True)
    assert clean["economic_history_complete"] and clean["economic_history_unchanged"]
    assert clean["zero_collateral_advance"] and clean["flat_seed_account_verified"]
    assert clean["account_reconciled"] is False
    assert clean["atomic_account_witness_available"] is False
    changed = probe_account(EconomicReader(changing=True), economic=True)
    assert changed["economic_history_unchanged"] is False
    assert changed["stable_bracketed_reads"] is False
    assert not probe_account(EconomicReader(nonempty=True), economic=True)[
        "flat_seed_account_verified"
    ]
    assert "synthetic-event" not in json.dumps(clean)


def test_economic_cursor_walk_duplicates_cycles_and_page_budget() -> None:
    class Pages(EconomicReader):
        def __init__(self, mode: str) -> None:
            super().__init__()
            self.mode = mode
            self.index = 0

        def get(
            self,
            endpoint: TournamentEndpoint,
            slug: str,
            market_id: str | None = None,
            *,
            tournament_id: str | None = None,
            cursor: str | None = None,
        ) -> PublicResponse:
            self.index += 1
            row = transaction()
            row["event_id"] = str(self.index)
            if self.mode == "duplicate":
                row["event_id"] = "same"
            next_cursor = (
                None
                if self.index == 2 and self.mode in ("ok", "duplicate")
                else ("same" if self.mode == "cycle" else str(self.index))
            )
            return PublicResponse(200, encoded(page([row], next_cursor)))

    assert len(_economic_history(Pages("ok"), SLUG, UUID)) == 2
    for mode in ("duplicate", "cycle", "budget"):
        with pytest.raises(SusqContractError):
            _economic_history(Pages(mode), SLUG, UUID)
