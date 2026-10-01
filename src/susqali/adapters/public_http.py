"""Bounded public GET transport. No credentials, arbitrary URLs or order endpoints."""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class PublicReadError(ValueError):
    """Only fixed error classifications may reach logs."""


class PublicEndpoint(StrEnum):
    POLYMARKET_MARKET = "polymarket_market"
    POLYMARKET_BOOK = "polymarket_book"
    KALSHI_MARKET = "kalshi_market"
    KALSHI_BOOK = "kalshi_book"
    SUSQ_RULE_PAGE = "susq_rule_page"


@dataclass(frozen=True, slots=True)
class PublicResponse:
    status: int
    body: bytes = field(repr=False)


class PublicTransport(Protocol):
    def get(self, endpoint: PublicEndpoint, identifier: str) -> PublicResponse: ...


def public_url(
    endpoint: PublicEndpoint, identifier: str, *, kalshi_compatibility: bool = False
) -> str:
    if not isinstance(endpoint, PublicEndpoint) or not isinstance(identifier, str):
        raise PublicReadError("invalid_public_request")
    pattern = (
        r"[0-9]{1,20}"
        if endpoint is PublicEndpoint.SUSQ_RULE_PAGE
        else (
            r"[0-9]{1,100}"
            if endpoint.value.startswith("polymarket")
            else r"[A-Z0-9][A-Z0-9.-]{0,99}"
        )
    )
    if re.fullmatch(pattern, identifier) is None:
        raise PublicReadError("invalid_public_identifier")
    if type(kalshi_compatibility) is not bool:
        raise PublicReadError("invalid_public_host_policy")
    url = (
        {
            PublicEndpoint.POLYMARKET_MARKET: "https://gamma-api.polymarket.com/markets/",
            PublicEndpoint.POLYMARKET_BOOK: "https://clob.polymarket.com/book?token_id=",
            PublicEndpoint.KALSHI_MARKET: "https://external-api.kalshi.com/trade-api/v2/markets/",
            PublicEndpoint.KALSHI_BOOK: "https://external-api.kalshi.com/trade-api/v2/markets/",
            PublicEndpoint.SUSQ_RULE_PAGE: "https://sig.thesuper.market/markets/",
        }[endpoint]
        + identifier
        + ("/orderbook?depth=10" if endpoint is PublicEndpoint.KALSHI_BOOK else "")
        + ("?tournament=midterm-elections" if endpoint is PublicEndpoint.SUSQ_RULE_PAGE else "")
    )
    if kalshi_compatibility and endpoint in (
        PublicEndpoint.KALSHI_MARKET,
        PublicEndpoint.KALSHI_BOOK,
    ):
        url = url.replace(
            "https://external-api.kalshi.com/", "https://api.elections.kalshi.com/", 1
        )
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: object, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        return None


def _fetch(url: str, timeout: float, maximum_bytes: int) -> PublicResponse:
    # Honor system HTTPS routing; redirects remain disabled.
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "Susqali/0.1 (read-only research)"},
        method="GET",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(maximum_bytes + 1)
            if len(body) > maximum_bytes:
                raise PublicReadError("response_too_large")
            return PublicResponse(response.status, body)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        return PublicResponse(status, b"")
    except (OSError, urllib.error.URLError):
        raise PublicReadError("network_unavailable") from None


@dataclass(frozen=True, slots=True)
class PublicHttpTransport:
    timeout_seconds: float = 10.0
    maximum_bytes: int = 1_000_000
    attempts: int = 3
    kalshi_compatibility: bool = False
    fetch: Callable[[str, float, int], PublicResponse] = field(default=_fetch, repr=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)

    def __post_init__(self) -> None:
        if (
            type(self.timeout_seconds) not in (int, float)
            or not 0 < self.timeout_seconds <= 30
            or type(self.maximum_bytes) is not int
            or not 1 <= self.maximum_bytes <= 1_000_000
            or type(self.attempts) is not int
            or not 1 <= self.attempts <= 3
            or type(self.kalshi_compatibility) is not bool
        ):
            raise PublicReadError("invalid_transport_policy")

    def get(self, endpoint: PublicEndpoint, identifier: str) -> PublicResponse:
        url = public_url(endpoint, identifier, kalshi_compatibility=self.kalshi_compatibility)
        for attempt in range(self.attempts):
            try:
                response = self.fetch(url, self.timeout_seconds, self.maximum_bytes)
                if (
                    not isinstance(response, PublicResponse)
                    or type(response.status) is not int
                    or not 100 <= response.status <= 599
                    or not isinstance(response.body, bytes)
                    or len(response.body) > self.maximum_bytes
                ):
                    raise PublicReadError("invalid_transport_response")
            except PublicReadError as exc:
                if str(exc) != "network_unavailable" or attempt == self.attempts - 1:
                    raise
            else:
                if response.status not in (429, 500, 502, 503, 504) or attempt == self.attempts - 1:
                    return response
            self.sleep(2.0**attempt)
        raise PublicReadError("network_unavailable")  # defensive; loop always returns or raises
