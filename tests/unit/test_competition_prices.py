import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.http import bulk_prices_url
from susqali.adapters.susq.prices import read_competition_prices
from susqali.adapters.susq.readonly import SusqContractError
from susqali.domain.values import Identifier
from tests.unit.test_susq_multiplex import mux
from tests.unit.test_susq_stream import TID


def catalog(repo_root: Path, count: int = 237) -> TournamentCatalog:
    template = next(iter(mux(repo_root).markets.values()))
    return TournamentCatalog(
        "midterm-elections",
        tuple(
            replace(
                template,
                market_id=Identifier(str(i)),
                exchanges=(replace(template.exchanges[0], exchange_id=Identifier(str(1000 + i))),),
            )
            for i in range(1, count + 1)
        ),
        3,
    )


class Reader:
    def __init__(self, subject: TournamentCatalog, fault: str = "") -> None:
        self.expected = {
            e.exchange_id.value: (m.market_id.value, e.option)
            for m in subject.markets
            for e in m.exchanges
        }
        self.calls: list[tuple[str, ...]] = []
        self.fault = fault

    def get_prices(self, ids: tuple[str, ...], tournament_id: str) -> PublicResponse:
        assert tournament_id == TID
        self.calls.append(ids)
        rows: list[dict[str, Any]] = [
            dict(
                exchangeId=i,
                marketId=self.expected[i][0],
                option=self.expected[i][1],
                latestPrice=0,
                bestBid=0,
                bestAsk=1,
                spread=1,
            )
            for i in ids
        ]
        body: dict[str, Any] = {"data": rows, "missingIds": []}
        if self.fault == "partial":
            rows.pop()
        elif self.fault == "missing":
            body["missingIds"] = [ids[0]]
        elif self.fault == "duplicate":
            rows[-1] = rows[0]
        elif self.fault == "order":
            rows.reverse()
        elif self.fault in ("exchangeId", "marketId", "option"):
            rows[0][self.fault] = "wrong"
        elif self.fault == "crossed":
            rows[0].update(bestBid=1, bestAsk=0)
        elif self.fault == "spread":
            rows[0]["spread"] = 0
        elif self.fault == "null_spread":
            rows[0]["bestBid"] = None
        elif self.fault == "invalid_price":
            rows[0]["latestPrice"] = True
        elif self.fault == "extra":
            rows[0]["private"] = "secret"
        elif self.fault == "null":
            rows[0].update(latestPrice=None, bestBid=None, bestAsk=None, spread=None)
        if self.fault == "http":
            return PublicResponse(503, b"private-error")
        return PublicResponse(200, json.dumps(body).encode())


def test_entire_competition_uses_three_explicit_scoped_batches(repo_root: Path) -> None:
    subject = catalog(repo_root)
    reader = Reader(subject)
    prices = read_competition_prices(reader, subject, TID)
    assert len(prices) == 237
    assert [len(ids) for ids in reader.calls] == [100, 100, 37]
    assert prices[0].bid == Decimal(0) and prices[0].ask == Decimal(1)
    assert not hasattr(prices[0], "event_timestamp")
    assert not hasattr(prices[0], "book_depth")
    url = bulk_prices_url(reader.calls[0], TID)
    assert "tournamentId=" + TID in url and "ids=1001%2C1002" in url


@pytest.mark.parametrize(
    "fault",
    [
        "partial",
        "missing",
        "duplicate",
        "order",
        "exchangeId",
        "marketId",
        "option",
        "crossed",
        "spread",
        "null_spread",
        "invalid_price",
        "extra",
        "http",
    ],
)
def test_partial_wrong_scope_or_inconsistent_sweep_fails_closed(
    repo_root: Path, fault: str
) -> None:
    subject = catalog(repo_root, 2)
    with pytest.raises(SusqContractError) as exc:
        read_competition_prices(Reader(subject, fault), subject, TID)
    assert "secret" not in str(exc.value) and "private" not in str(exc.value)


def test_empty_book_is_discovery_only_and_null_prices_are_preserved(repo_root: Path) -> None:
    subject = catalog(repo_root, 1)
    assert read_competition_prices(Reader(subject, "null"), subject, TID)[0].bid is None
    with pytest.raises(SusqContractError, match="catalog_invalid"):
        read_competition_prices(Reader(subject), replace(subject, markets=()), TID)
    with pytest.raises(SusqContractError, match="catalog_invalid"):
        read_competition_prices(Reader(subject), replace(subject, markets=subject.markets * 2), TID)


@pytest.mark.parametrize(
    "ids", [(), ("1", "1"), ("01",), ("0",), ("-1",), (str(2**63),), ("1",) * 101]
)
def test_invalid_bulk_requests_never_build_a_url(ids: tuple[str, ...]) -> None:
    with pytest.raises(PublicReadError, match="invalid_bulk_prices_scope"):
        bulk_prices_url(ids, TID)


def test_tournament_scope_is_mandatory() -> None:
    with pytest.raises(PublicReadError, match="invalid_bulk_prices_scope"):
        bulk_prices_url(("1",), "")
