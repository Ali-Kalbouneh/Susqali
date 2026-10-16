import json
from decimal import Decimal
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.economic import parse_collateral, parse_economic
from susqali.adapters.susq.http import TournamentEndpoint, tournament_url
from susqali.adapters.susq.readonly import SusqContractError
from susqali.app.account_probe import _economic_history, _opening_balance_only, probe_account
from susqali.domain.values import Identifier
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


def test_economic_contract_and_collateral_links_survive_without_profile_metadata() -> None:
    row = transaction()
    row.update(
        exchangeId="36",
        marketId="318",
        componentId="36-37",
        settlementOption="YES",
        costBasis=12.5,
        settlementType="MARKET_SETTLEMENT_WIN",
    )
    entry = parse_economic(encoded(page([row])), UUID).entries[0]
    assert entry.exchange_id == Identifier("36") and entry.market_id == Identifier("318")
    assert entry.component_id == "36-37" and entry.settlement_option == "YES"
    assert entry.cost_basis == Decimal("12.5") and entry.settlement_type == "MARKET_SETTLEMENT_WIN"
    assert not hasattr(entry, "market_title") and not hasattr(entry, "description")
    assert "36-37" not in repr(entry)


@pytest.mark.parametrize(
    "field,value",
    [
        ("exchangeId", True),
        ("marketId", {}),
        ("componentId", 1),
        ("componentId", "x" * 257),
        ("settlementOption", False),
        ("settlementType", []),
        ("costBasis", -1),
        ("costBasis", "12.5"),
    ],
)
def test_invalid_economic_links_and_cost_basis_fail_closed(field: str, value: object) -> None:
    row = transaction()
    row[field] = value
    with pytest.raises(SusqContractError):
        parse_economic(encoded(page([row])), UUID)


@pytest.mark.parametrize(
    "field,value",
    [
        ("exchangeId", "36"),
        ("marketId", "318"),
        ("componentId", "36-37"),
        ("settlementOption", "YES"),
        ("costBasis", 0),
        ("settlementType", "MARKET_SETTLEMENT_WIN"),
    ],
)
def test_contract_linked_deposit_cannot_initialize_flat_seed(field: str, value: object) -> None:
    row = transaction()
    row.update(event_type="deposit", transactionType="OPENING_BALANCE", amount=100000)
    assert _opening_balance_only(
        parse_economic(encoded(page([row])), UUID).entries, Decimal(100000)
    )
    row[field] = value
    assert not _opening_balance_only(
        parse_economic(encoded(page([row])), UUID).entries, Decimal(100000)
    )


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


@pytest.mark.parametrize(
    "mutation", ["none", "amount", "kind", "type", "quantity", "price", "order", "advance", "extra"]
)
def test_only_exact_single_opening_balance_is_initialization(mutation: str) -> None:
    class Opening(EconomicReader):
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
                row = transaction()
                row.update(
                    event_id="opening-event",
                    event_type="deposit",
                    transactionType="OPENING_BALANCE",
                    amount=100000,
                )
                if mutation == "amount":
                    row["amount"] -= 1
                elif mutation == "kind":
                    row["event_type"] = "settlement"
                elif mutation == "type":
                    row["transactionType"] = "OTHER"
                elif mutation == "quantity":
                    row["quantity"] = 1
                elif mutation == "price":
                    row["price"] = 0.5
                elif mutation == "order":
                    row["orderType"] = "BUY"
                elif mutation == "advance":
                    row["outstandingAdvanceAfter"] = 1
                rows = [row]
                if mutation == "extra":
                    rows.append(transaction())
                return PublicResponse(200, encoded(page(rows)))
            return super().get(
                endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor
            )

    result = probe_account(Opening(), economic=True, parallel=True)
    assert result["opening_balance_only"] is (mutation == "none")
    assert result["flat_seed_account_verified"] is (mutation == "none")
    assert result["account_reconciled"] is False


def test_parallel_rounds_are_bounded_joined_and_keep_cash_brackets_ordered() -> None:
    import threading

    class Concurrent(EconomicReader):
        def __init__(self, fail: bool = False) -> None:
            super().__init__()
            self.lock = threading.Lock()
            self.barriers = [threading.Barrier(5), threading.Barrier(5)]
            self.views: dict[TournamentEndpoint, int] = {}
            self.active = 0
            self.peak = 0
            self.info_reads = 0
            self.fail = fail

        def get(
            self,
            endpoint: TournamentEndpoint,
            slug: str,
            market_id: str | None = None,
            *,
            tournament_id: str | None = None,
            cursor: str | None = None,
        ) -> PublicResponse:
            if endpoint is TournamentEndpoint.INFO:
                with self.lock:
                    assert self.active == 0
                    assert sum(self.views.values()) == (0 if self.info_reads == 0 else 10)
                    self.info_reads += 1
                return super().get(
                    endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor
                )
            with self.lock:
                index = self.views.get(endpoint, 0)
                if index == 1:
                    assert all(count >= 1 for count in self.views.values())
                    assert len(self.views) == 5
                self.views[endpoint] = index + 1
                self.active += 1
                self.peak = max(self.peak, self.active)
            try:
                self.barriers[index].wait(timeout=3)
                if self.fail and endpoint is TournamentEndpoint.TRANSACTIONS:
                    raise PublicReadError("network_unavailable")
                return super().get(
                    endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor
                )
            finally:
                with self.lock:
                    self.active -= 1

    reader = Concurrent()
    result = probe_account(reader, economic=True, parallel=True)
    assert result["parallel_read_rounds"] and result["stable_bracketed_reads"]
    assert reader.peak == 5 and reader.active == 0 and reader.info_reads == 2
    reader = Concurrent(fail=True)
    with pytest.raises(PublicReadError, match="network_unavailable"):
        probe_account(reader, economic=True, parallel=True)
    assert reader.active == 0 and reader.info_reads == 1


@pytest.mark.parametrize("advance", [0, 1])
def test_current_collateral_available_advance_never_changes_outstanding_components(
    advance: int,
) -> None:
    legacy = {"data": [component()]}
    assert parse_collateral(
        encoded(dict(legacy, availableAdvance=advance)), UUID
    ) == parse_collateral(encoded(legacy), UUID)
    assert parse_collateral(encoded({"data": [], "availableAdvance": advance}), UUID) == ()
    assert parse_collateral(b'{"data":[],"availableAdvance":0.35}', UUID) == ()


@pytest.mark.parametrize("advance", [-1, True, None, "invalid"])
def test_current_collateral_rejects_invalid_available_advance(advance: object) -> None:
    with pytest.raises(SusqContractError):
        parse_collateral(encoded({"data": [], "availableAdvance": advance}), UUID)
