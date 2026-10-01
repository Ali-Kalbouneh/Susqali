from collections.abc import Callable

import pytest

from susqali.adapters.public_http import (
    PublicEndpoint,
    PublicHttpTransport,
    PublicReadError,
    PublicResponse,
    _NoRedirect,
    public_url,
)
from susqali.adapters.susq.http import TournamentEndpoint, tournament_url


@pytest.mark.parametrize("identifier", ["", "-x", "../account", "1?x=2", "1\n", "x", "1" * 101])
def test_public_identifiers_cannot_redirect_or_inject(identifier: str) -> None:
    with pytest.raises(PublicReadError):
        public_url(PublicEndpoint.POLYMARKET_MARKET, identifier)


def test_fixed_public_get_endpoints_and_redirect_rejection() -> None:
    assert public_url(PublicEndpoint.POLYMARKET_BOOK, "123").endswith("book?token_id=123")
    assert public_url(PublicEndpoint.KALSHI_BOOK, "KX-26-D").endswith("/KX-26-D/orderbook?depth=10")
    _NoRedirect().redirect_request(None, None, 302, "", None, "https://evil.invalid")
    with pytest.raises(PublicReadError):
        public_url("orders", "123")  # type: ignore[arg-type]
    with pytest.raises(PublicReadError):
        public_url(PublicEndpoint.KALSHI_MARKET, 123)  # type: ignore[arg-type]


@pytest.mark.parametrize("status", [301, 401, 403, 404, 409])
def test_permanent_http_failure_has_no_retry(status: int) -> None:
    waits: list[float] = []
    transport = PublicHttpTransport(
        fetch=lambda *_: PublicResponse(status, b""), sleep=waits.append
    )
    assert transport.get(PublicEndpoint.POLYMARKET_MARKET, "123").status == status
    assert waits == []


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retry_budget_is_bounded_and_recovers(status: int) -> None:
    responses = iter([PublicResponse(status, b""), PublicResponse(200, b"{}")])
    waits: list[float] = []
    transport = PublicHttpTransport(fetch=lambda *_: next(responses), sleep=waits.append)
    assert transport.get(PublicEndpoint.POLYMARKET_MARKET, "123").status == 200
    assert waits == [1.0]
    failed = PublicHttpTransport(fetch=lambda *_: PublicResponse(status, b""), sleep=waits.append)
    assert failed.get(PublicEndpoint.POLYMARKET_MARKET, "123").status == status
    assert waits == [1.0, 1.0, 2.0]


def test_network_failures_exhaust_budget_and_size_failures_do_not_retry() -> None:
    waits: list[float] = []

    def unavailable(*_: object) -> PublicResponse:
        raise PublicReadError("network_unavailable")

    with pytest.raises(PublicReadError, match="network_unavailable"):
        PublicHttpTransport(fetch=unavailable, sleep=waits.append).get(
            PublicEndpoint.KALSHI_MARKET, "KX"
        )
    assert waits == [1.0, 2.0]
    with pytest.raises(PublicReadError, match="invalid_transport_response"):
        PublicHttpTransport(maximum_bytes=1, fetch=lambda *_: PublicResponse(200, b"xx")).get(
            PublicEndpoint.KALSHI_MARKET, "KX"
        )


@pytest.mark.parametrize(
    "options",
    [{"attempts": 0}, {"attempts": 4}, {"timeout_seconds": float("nan")}, {"maximum_bytes": 0}],
)
def test_transport_policy_bounds(options: dict[str, int | float]) -> None:
    with pytest.raises(PublicReadError):
        PublicHttpTransport(**options)  # type: ignore[arg-type]


def test_authenticated_route_allowlist() -> None:
    assert tournament_url(TournamentEndpoint.MARKET_DETAIL, "midterm-elections", "318").endswith(
        "/markets/318"
    )
    assert tournament_url(TournamentEndpoint.POSITIONS, "midterm-elections").endswith(
        "/portfolio/positions"
    )
    assert "limit=100" in tournament_url(TournamentEndpoint.MARKETS, "midterm-elections")
    calls: tuple[Callable[[], str], ...] = (
        lambda: tournament_url(TournamentEndpoint.MARKET_DETAIL, "midterm-elections", "../orders"),
        lambda: tournament_url(TournamentEndpoint.POSITIONS, "../account"),
        lambda: tournament_url(TournamentEndpoint.POSITIONS, "midterm-elections", "318"),
        lambda: tournament_url("orders", "midterm-elections"),  # type: ignore[arg-type]
    )
    for call in calls:
        with pytest.raises(PublicReadError):
            call()
