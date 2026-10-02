import io
import urllib.error
from email.message import Message
from types import SimpleNamespace
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError
from susqali.adapters.susq.http import TournamentEndpoint, TournamentReadTransport
from susqali.operations.secrets import ApiCredential


class Reply:
    status = 200

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> "Reply":
        return self

    def __exit__(self, *_: Any) -> None:
        pass

    def read(self, limit: int) -> bytes:
        return self.body[:limit]


def test_tournament_get_headers_size_and_secret_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    def open_request(request: Any, *, timeout: int) -> Reply:
        assert request.get_method() == "GET" and timeout == 10
        assert request.get_header("Authorization") == "Bearer synthetic-credential"
        assert request.full_url.endswith("/midterm-elections/portfolio/positions")
        return Reply(b"{}")

    monkeypatch.setattr(
        "urllib.request.build_opener", lambda *_: SimpleNamespace(open=open_request)
    )
    client = TournamentReadTransport(ApiCredential("synthetic-credential"))
    assert client.get(TournamentEndpoint.POSITIONS, "midterm-elections").body == b"{}"
    assert "synthetic-credential" not in repr(client)
    monkeypatch.setattr(
        "urllib.request.build_opener",
        lambda *_: SimpleNamespace(open=lambda *a, **k: Reply(b"x" * 5000001)),
    )
    with pytest.raises(PublicReadError, match="response_too_large"):
        client.get(TournamentEndpoint.POSITIONS, "midterm-elections")
    with pytest.raises(PublicReadError, match="invalid_tournament_credential"):
        TournamentReadTransport("invalid").get(TournamentEndpoint.INFO, "midterm-elections")  # type: ignore[arg-type]


def test_rate_limit_closes_private_error_body_and_applies_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    budget = SimpleNamespace(
        wait=lambda **_: calls.append("wait"), cooldown=lambda: calls.append("cooldown")
    )
    monkeypatch.setattr("susqali.adapters.susq.http.read_budget", lambda _: budget)
    private = io.BytesIO(b"private account error")

    def unavailable(*_: Any, **__: Any) -> Reply:
        raise urllib.error.HTTPError(
            "https://sig.thesuper.market", 429, "private error", Message(), private
        )

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=unavailable))
    result = TournamentReadTransport(ApiCredential("test")).get(
        TournamentEndpoint.INFO, "midterm-elections"
    )
    assert result.status == 429 and result.body == b"" and private.closed
    assert calls == ["wait", "cooldown"]


def test_network_and_budget_failures_emit_fixed_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(*_: Any, **__: Any) -> Reply:
        raise OSError("sensitive network error")

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=unavailable))
    client = TournamentReadTransport(ApiCredential("test"))
    with pytest.raises(PublicReadError, match="network_unavailable"):
        client.get(TournamentEndpoint.INFO, "midterm-elections")

    def failed(**_: Any) -> None:
        raise RuntimeError("sensitive wait error")

    monkeypatch.setattr(
        "susqali.adapters.susq.http.read_budget", lambda _: SimpleNamespace(wait=failed)
    )
    with pytest.raises(PublicReadError, match="read_budget_unavailable"):
        client.get(TournamentEndpoint.INFO, "midterm-elections")
