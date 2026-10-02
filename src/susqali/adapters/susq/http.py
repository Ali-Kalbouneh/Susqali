"""Authenticated read-only GETs with explicit validated tournament boundaries."""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlencode

from susqali.adapters.public_http import PublicReadError, PublicResponse, _NoRedirect
from susqali.adapters.susq.budget import read_budget
from susqali.operations.secrets import ApiCredential


class TournamentEndpoint(StrEnum):
    MARKETS = "markets"
    MARKET_DETAIL = "market_detail"
    POSITIONS = "positions"
    INFO = "info"
    ORDERS = "orders"
    FILLS = "fills"
    TRANSACTIONS = "transactions"
    COLLATERAL = "collateral"


def leaderboard_url(slug: str, *, offset: int = 0) -> str:
    if (
        not isinstance(slug, str)
        or re.fullmatch(r"[a-z0-9-]{1,100}", slug) is None
        or type(offset) is not int
        or not 0 <= offset <= 1_000_000
    ):
        raise PublicReadError("invalid_leaderboard_request")
    return f"https://sig.thesuper.market/api/v1/tournaments/{slug}/leaderboard?" + urlencode(
        {"period": "all", "sort": "pnl", "limit": "100", "offset": str(offset)}
    )


def order_read_url(order_id: int, *, fills: bool = False, cursor: str | None = None) -> str:
    if type(order_id) is not int or not 0 < order_id < 2**63 or type(fills) is not bool:
        raise PublicReadError("invalid_order_read_request")
    if cursor is not None and (
        not fills
        or not isinstance(cursor, str)
        or not 1 <= len(cursor) <= 2048
        or any(ord(c) < 32 or ord(c) > 126 for c in cursor)
    ):
        raise PublicReadError("invalid_order_read_cursor")
    base = f"https://sig.thesuper.market/api/v1/orders/{order_id}"
    if not fills:
        return base
    query = {"limit": "200"}
    if cursor is not None:
        query["cursor"] = cursor
    return base + "/fills?" + urlencode(query)


def expired_orders_url(tournament_id: str, exchange_id: str, cursor: str | None = None) -> str:
    if (
        not isinstance(tournament_id, str)
        or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", tournament_id) is None
        or not isinstance(exchange_id, str)
        or re.fullmatch(r"[0-9]{1,20}", exchange_id) is None
        or (
            cursor is not None
            and (
                not isinstance(cursor, str)
                or not 1 <= len(cursor) <= 2048
                or any(ord(c) < 32 or ord(c) > 126 for c in cursor)
            )
        )
    ):
        raise PublicReadError("invalid_expired_order_request")
    query = {
        "limit": "200",
        "status": "expired",
        "tournamentId": tournament_id,
        "exchangeId": exchange_id,
    }
    if cursor is not None:
        query["cursor"] = cursor
    return "https://sig.thesuper.market/api/v1/orders?" + urlencode(query)


def tournament_url(
    endpoint: TournamentEndpoint,
    slug: str,
    market_id: str | None = None,
    *,
    tournament_id: str | None = None,
    cursor: str | None = None,
) -> str:
    if (
        not isinstance(endpoint, TournamentEndpoint)
        or not isinstance(slug, str)
        or re.fullmatch(r"[a-z0-9-]{1,100}", slug) is None
    ):
        raise PublicReadError("invalid_tournament_request")
    base = f"https://sig.thesuper.market/api/v1/tournaments/{slug}"
    if endpoint is TournamentEndpoint.COLLATERAL:
        if (
            market_id is not None
            or cursor is not None
            or not isinstance(tournament_id, str)
            or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", tournament_id) is None
        ):
            raise PublicReadError("tournament_scope_required")
        return "https://sig.thesuper.market/api/v1/portfolio/collateral?" + urlencode(
            {"tournamentId": tournament_id}
        )
    if endpoint in (
        TournamentEndpoint.ORDERS,
        TournamentEndpoint.FILLS,
        TournamentEndpoint.TRANSACTIONS,
    ):
        if market_id is not None or (
            cursor is not None
            and (
                not isinstance(cursor, str)
                or not 1 <= len(cursor) <= 2048
                or any(ord(c) < 32 or ord(c) > 126 for c in cursor)
            )
        ):
            raise PublicReadError("invalid_history_request")
        query = {"limit": "200"}
        if endpoint is TournamentEndpoint.ORDERS:
            if (
                not isinstance(tournament_id, str)
                or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", tournament_id)
                is None
            ):
                raise PublicReadError("tournament_scope_required")
            query.update(tournamentId=tournament_id, status="all")
            base = "https://sig.thesuper.market/api/v1/orders"
        else:
            if tournament_id is not None:
                raise PublicReadError("unexpected_tournament_scope")
            base += "/portfolio/" + endpoint.value
        if cursor is not None:
            query["cursor"] = cursor
        return base + "?" + urlencode(query)
    if endpoint is TournamentEndpoint.MARKETS:
        if (
            market_id is not None
            or tournament_id is not None
            or (
                cursor is not None
                and (
                    not isinstance(cursor, str)
                    or not 1 <= len(cursor) <= 2048
                    or any(ord(c) < 32 or ord(c) > 126 for c in cursor)
                )
            )
        ):
            raise PublicReadError("invalid_catalog_request")
        query = {"limit": "100"}
        if cursor is not None:
            query["cursor"] = cursor
        return base + "/markets?" + urlencode(query)
    if tournament_id is not None or cursor is not None:
        raise PublicReadError("unexpected_history_parameters")
    if endpoint is TournamentEndpoint.MARKET_DETAIL:
        if not isinstance(market_id, str) or re.fullmatch(r"[0-9]{1,20}", market_id) is None:
            raise PublicReadError("invalid_tournament_market")
        return f"{base}/markets/{market_id}"
    if market_id is not None:
        raise PublicReadError("unexpected_tournament_market")
    if endpoint is TournamentEndpoint.INFO:
        return base
    return base + "/portfolio/positions"


@dataclass(frozen=True, slots=True)
class TournamentReadTransport:
    credential: ApiCredential = field(repr=False)

    def get_prices(self, exchange_ids: tuple[str, ...], tournament_id: str) -> PublicResponse:
        return self._get(bulk_prices_url(exchange_ids, tournament_id), market_data=True)

    def get_leaderboard(self, slug: str, *, offset: int = 0) -> PublicResponse:
        return self._get(leaderboard_url(slug, offset=offset), market_data=True)

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        url = tournament_url(endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor)
        return self._get(
            url,
            market_data=endpoint in (TournamentEndpoint.MARKETS, TournamentEndpoint.MARKET_DETAIL),
        )

    def get_order(
        self, order_id: int, *, fills: bool = False, cursor: str | None = None
    ) -> PublicResponse:
        # The response reader must enforce the expected tournament: these paths
        # derive scope from order ID rather than accepting a tournament query.
        return self._get(order_read_url(order_id, fills=fills, cursor=cursor))

    def get_expired_orders(
        self,
        tournament_id: str,
        exchange_id: str,
        *,
        cursor: str | None = None,
    ) -> PublicResponse:
        return self._get(expired_orders_url(tournament_id, exchange_id, cursor))

    def _get(self, url: str, *, market_data: bool = False) -> PublicResponse:
        if not isinstance(self.credential, ApiCredential):
            raise PublicReadError("invalid_tournament_credential")
        budget = read_budget(self.credential)
        try:
            budget.wait(market_data=market_data)
        except RuntimeError:
            raise PublicReadError("read_budget_unavailable") from None
        opener = urllib.request.build_opener(_NoRedirect())
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "Authorization": "Bearer " + self.credential.value,
            },
            method="GET",
        )
        try:
            with opener.open(request, timeout=10) as response:
                body = response.read(5_000_001)
                if len(body) > 5_000_000:
                    raise PublicReadError("response_too_large")
                return PublicResponse(response.status, body)
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status == 429:
                budget.cooldown()
            return PublicResponse(status, b"")
        except (OSError, urllib.error.URLError):
            raise PublicReadError("network_unavailable") from None


def bulk_prices_url(exchange_ids: tuple[str, ...], tournament_id: str) -> str:
    if (
        not isinstance(exchange_ids, tuple)
        or not 1 <= len(exchange_ids) <= 100
        or any(
            not isinstance(identifier, str)
            or re.fullmatch(r"[1-9][0-9]{0,18}", identifier) is None
            or int(identifier) >= 2**63
            for identifier in exchange_ids
        )
        or len(set(exchange_ids)) != len(exchange_ids)
        or not isinstance(tournament_id, str)
        or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", tournament_id) is None
    ):
        raise PublicReadError("invalid_bulk_prices_scope")
    return "https://sig.thesuper.market/api/v1/exchanges/prices?" + urlencode(
        {"ids": ",".join(exchange_ids), "tournamentId": tournament_id}
    )
