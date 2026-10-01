"""Authenticated tournament-scoped GETs only; no global or order endpoints."""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from enum import StrEnum

from susqali.adapters.public_http import PublicReadError, PublicResponse, _NoRedirect
from susqali.operations.secrets import ApiCredential


class TournamentEndpoint(StrEnum):
    MARKETS = "markets"
    MARKET_DETAIL = "market_detail"
    POSITIONS = "positions"


def tournament_url(endpoint: TournamentEndpoint, slug: str, market_id: str | None = None) -> str:
    if (
        not isinstance(endpoint, TournamentEndpoint)
        or not isinstance(slug, str)
        or re.fullmatch(r"[a-z0-9-]{1,100}", slug) is None
    ):
        raise PublicReadError("invalid_tournament_request")
    base = f"https://sig.thesuper.market/api/v1/tournaments/{slug}"
    if endpoint is TournamentEndpoint.MARKET_DETAIL:
        if not isinstance(market_id, str) or re.fullmatch(r"[0-9]{1,20}", market_id) is None:
            raise PublicReadError("invalid_tournament_market")
        return f"{base}/markets/{market_id}"
    if market_id is not None:
        raise PublicReadError("unexpected_tournament_market")
    return base + (
        "/markets?limit=100" if endpoint is TournamentEndpoint.MARKETS else "/portfolio/positions"
    )


@dataclass(frozen=True, slots=True)
class TournamentReadTransport:
    credential: ApiCredential = field(repr=False)

    def get(
        self, endpoint: TournamentEndpoint, slug: str, market_id: str | None = None
    ) -> PublicResponse:
        url = tournament_url(endpoint, slug, market_id)
        if not isinstance(self.credential, ApiCredential):
            raise PublicReadError("invalid_tournament_credential")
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
            return PublicResponse(status, b"")
        except (OSError, urllib.error.URLError):
            raise PublicReadError("network_unavailable") from None
