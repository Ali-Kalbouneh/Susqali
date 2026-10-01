import json
from pathlib import Path

import pytest

from susqali.adapters.public_http import PublicEndpoint, PublicReadError, PublicResponse
from susqali.app.public_probe import probe_public_references


class FakePublicTransport:
    def __init__(self, responses: list[PublicResponse | PublicReadError]) -> None:
        self.responses = iter(responses)
        self.calls: list[PublicEndpoint] = []

    def get(self, endpoint: PublicEndpoint, identifier: str) -> PublicResponse:
        self.calls.append(endpoint)
        response = next(self.responses)
        if isinstance(response, PublicReadError):
            raise response
        return response


def payloads(repo_root: Path) -> tuple[bytes, bytes]:
    market = json.loads((repo_root / "tests/fixtures/polymarket/market_detail.json").read_bytes())
    market.update(id="123", clobTokenIds='["1234","5678"]', outcomes='["Yes","No"]')
    book = json.loads((repo_root / "tests/fixtures/polymarket/book_snapshot.json").read_bytes())
    book["asset_id"] = "1234"
    return json.dumps(market).encode(), json.dumps(book).encode()


def test_public_probe_validates_book_identity_but_never_confers_authority(repo_root: Path) -> None:
    market, book = payloads(repo_root)
    transport = FakePublicTransport(
        [PublicResponse(200, market), PublicResponse(200, b"{}"), PublicResponse(200, book)]
    )
    result = probe_public_references(transport, polymarket_market_id="123", kalshi_ticker="KX-26-D")
    assert not result["mapping_approved"] and not result["shadow_ready"]
    assert not result["order_submission_available"]
    assert transport.calls == [
        PublicEndpoint.POLYMARKET_MARKET,
        PublicEndpoint.KALSHI_MARKET,
        PublicEndpoint.POLYMARKET_BOOK,
    ]
    assert '"health": "parsed"' in json.dumps(result)


@pytest.mark.parametrize(
    "response",
    [
        PublicResponse(403, b"private-error"),
        PublicResponse(200, b"{}"),
        PublicReadError("network_unavailable"),
    ],
)
def test_unusable_metadata_never_triggers_book_read(
    response: PublicResponse | PublicReadError,
) -> None:
    transport = FakePublicTransport([response, PublicReadError("network_unavailable")])
    result = probe_public_references(transport, polymarket_market_id="123", kalshi_ticker="KX")
    assert len(transport.calls) == 2
    assert "private-error" not in json.dumps(result)


@pytest.mark.parametrize("kind", ["mismatch", "empty", "malformed", "forbidden", "network"])
def test_book_failures_stay_unusable_and_empty_books_do_not_invent_quotes(
    repo_root: Path, kind: str
) -> None:
    market, book = payloads(repo_root)
    decoded = json.loads(book)
    if kind == "mismatch":
        decoded["market"] = "other-condition"
    if kind == "empty":
        decoded.update(bids=[], asks=[])
    response: PublicResponse | PublicReadError = PublicResponse(200, json.dumps(decoded).encode())
    if kind == "malformed":
        response = PublicResponse(200, b"{}")
    if kind == "forbidden":
        response = PublicResponse(403, b"private-error")
    if kind == "network":
        response = PublicReadError("network_unavailable")
    transport = FakePublicTransport(
        [PublicResponse(200, market), PublicResponse(403, b""), response]
    )
    result = probe_public_references(transport, polymarket_market_id="123", kalshi_ticker="KX")
    assert not result["shadow_ready"]
    assert "private-error" not in json.dumps(result)


def test_metadata_identity_mismatch_is_rejected(repo_root: Path) -> None:
    market, _ = payloads(repo_root)
    transport = FakePublicTransport([PublicResponse(200, market), PublicResponse(403, b"")])
    result = probe_public_references(transport, polymarket_market_id="124", kalshi_ticker="KX")
    assert "unusable" in json.dumps(result)
    assert len(transport.calls) == 2
