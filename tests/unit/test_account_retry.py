from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.account_retry import RetryingAccountReads
from susqali.adapters.susq.http import TournamentEndpoint


class Reader:
    def __init__(self, results: list[PublicResponse | PublicReadError]) -> None:
        self.results = results
        self.calls: list[tuple[object, ...]] = []

    def get(
        self, endpoint: TournamentEndpoint, slug: str, market_id: str | None = None, **kwargs: Any
    ) -> PublicResponse:
        self.calls.append((endpoint, slug, market_id, kwargs))
        result = self.results.pop(0)
        if isinstance(result, PublicReadError):
            raise result
        return result


@pytest.mark.parametrize("fault", ["network", 500, 502, 503, 504])
def test_retry_preserves_scope_cursor_and_is_bounded(fault: str | int) -> None:
    failure = (
        PublicReadError("network_unavailable")
        if fault == "network"
        else PublicResponse(int(fault), b"")
    )
    reader = Reader([failure, failure, PublicResponse(200, b"{}")])
    delays: list[float] = []
    result = RetryingAccountReads(reader, sleeper=delays.append).get(
        TournamentEndpoint.ORDERS, "midterm-elections", tournament_id="scope", cursor="cursor"
    )
    assert result.status == 200 and delays == [1, 2]
    assert len(reader.calls) == 3 and reader.calls[0] == reader.calls[1] == reader.calls[2]
    assert reader.calls[0][3] == {"tournament_id": "scope", "cursor": "cursor"}


@pytest.mark.parametrize("status", [200, 400, 401, 403, 404, 409, 429])
def test_schema_auth_scope_and_rate_errors_are_not_retried(status: int) -> None:
    response = PublicResponse(status, b"{}")
    reader = Reader([response])
    result = RetryingAccountReads(reader, sleeper=lambda _: pytest.fail("retry slept")).get(
        TournamentEndpoint.INFO, "midterm-elections"
    )
    assert result == response and len(reader.calls) == 1


@pytest.mark.parametrize("reason", ["network_unavailable", "invalid_tournament_request"])
def test_exhausted_network_and_nontransport_failure_propagate(reason: str) -> None:
    reader = Reader([PublicReadError(reason)] * 3)
    delays: list[float] = []
    with pytest.raises(PublicReadError, match=reason):
        RetryingAccountReads(reader, sleeper=delays.append).get(
            TournamentEndpoint.POSITIONS, "midterm-elections"
        )
    assert len(reader.calls) == (3 if reason == "network_unavailable" else 1)
    assert delays == ([1, 2] if reason == "network_unavailable" else [])


def test_exhausted_http_failures_return_failure_not_previous_data() -> None:
    reader = Reader([PublicResponse(503, b"")] * 3)
    result = RetryingAccountReads(reader, sleeper=lambda _: None).get(
        TournamentEndpoint.FILLS, "midterm-elections"
    )
    assert result.status == 503 and len(reader.calls) == 3


@pytest.mark.parametrize("endpoint", [TournamentEndpoint.MARKETS, TournamentEndpoint.MARKET_DETAIL])
def test_wrapper_is_account_get_only(endpoint: TournamentEndpoint) -> None:
    reader = Reader([])
    with pytest.raises(PublicReadError, match="account_retry_scope_invalid"):
        RetryingAccountReads(reader).get(endpoint, "midterm-elections")
    assert reader.calls == []
