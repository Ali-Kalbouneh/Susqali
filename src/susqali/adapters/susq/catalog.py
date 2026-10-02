"""Complete bounded tournament discovery; catalogue prices are not trading books."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.http import TournamentEndpoint, tournament_url
from susqali.adapters.susq.readonly import (
    SusqContractError,
    TournamentMarket,
    parse_tournament_markets,
)


class CatalogReader(Protocol):
    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse: ...


@dataclass(frozen=True, slots=True)
class TournamentCatalog:
    slug: str
    markets: tuple[TournamentMarket, ...]
    pages: int


def read_tournament_catalog(
    reader: CatalogReader, slug: str, *, sleeper: Callable[[float], None] = time.sleep
) -> TournamentCatalog:
    """Follow every page, rejecting duplicates, cycles and changing totals.

    This is a discovery observation, not an atomic venue snapshot or permission
    to trade. Detail/rule/book validation is still required before each decision.
    """
    tournament_url(TournamentEndpoint.MARKETS, slug)
    rows: dict[str, TournamentMarket] = {}
    exchanges: set[str] = set()
    cursors: set[str] = set()
    cursor = None
    total = None
    for page_number in range(1, 101):
        response = _read_page(reader, slug, cursor, sleeper)
        if response.status != 200:
            raise SusqContractError("competition_catalog_unavailable")
        page = parse_tournament_markets(response.body)
        if (
            page.total > 10000
            or (total is not None and page.total != total)
            or len(page.markets) > page.limit
            or (page.has_more and not page.markets)
        ):
            raise SusqContractError("competition_catalog_incomplete")
        total = page.total
        for market in page.markets:
            if market.market_id.value in rows:
                raise SusqContractError("competition_catalog_duplicate_market")
            for exchange in market.exchanges:
                if exchange.exchange_id.value in exchanges:
                    raise SusqContractError("competition_catalog_duplicate_exchange")
                exchanges.add(exchange.exchange_id.value)
            rows[market.market_id.value] = market
        if len(rows) > total:
            raise SusqContractError("competition_catalog_incomplete")
        if not page.has_more:
            if page.next_cursor is not None or len(rows) != total:
                raise SusqContractError("competition_catalog_incomplete")
            return TournamentCatalog(slug, tuple(rows[k] for k in sorted(rows)), page_number)
        if page.next_cursor is None or page.next_cursor in cursors or len(rows) >= total:
            raise SusqContractError("competition_catalog_cursor_invalid")
        tournament_url(TournamentEndpoint.MARKETS, slug, cursor=page.next_cursor)
        cursors.add(page.next_cursor)
        cursor = page.next_cursor
    raise SusqContractError("competition_catalog_page_budget_exhausted")


def _read_page(
    reader: CatalogReader, slug: str, cursor: str | None, sleeper: Callable[[float], None]
) -> PublicResponse:
    for attempt in range(3):
        try:
            response = reader.get(TournamentEndpoint.MARKETS, slug, cursor=cursor)
        except PublicReadError as exc:
            if str(exc) != "network_unavailable":
                raise
        else:
            if response.status not in (429, 500, 502, 503, 504):
                return response
        if attempt == 2:
            raise SusqContractError("competition_catalog_unavailable") from None
        sleeper(float(2**attempt))
    raise AssertionError("bounded_read_attempts_exhausted")  # pragma: no cover
