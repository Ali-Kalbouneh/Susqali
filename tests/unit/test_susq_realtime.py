import json
from datetime import UTC, datetime
from typing import Any

import pytest

from susqali.adapters.susq.realtime import (
    RealtimeSession,
    SusqRealtimeError,
    mint_realtime_session,
    tournament_identity,
)
from susqali.operations.secrets import ApiCredential


def session_payload() -> dict[str, Any]:
    return {
        "token": "synthetic-jwt",
        "anonKey": "synthetic-publishable",
        "supabaseUrl": "https://test-project.supabase.co",
        "expiresAt": "2026-10-01T15:00:00Z",
        "channels": {"user": "user:synthetic"},
    }


def test_token_repr_and_private_tournament_topic() -> None:
    session = RealtimeSession.parse(json.dumps(session_payload()).encode())
    assert "synthetic-jwt" not in repr(session) and "synthetic-publishable" not in repr(session)
    assert session.expires_at == datetime(2026, 10, 1, 15, tzinfo=UTC)
    assert session.websocket_url().startswith(
        "wss://test-project.supabase.co/realtime/v1/websocket?"
    )
    join = session.join("00000000-0000-0000-0000-000000000001", "318")
    assert join["topic"] == "realtime:tournament:00000000-0000-0000-0000-000000000001:market:318"
    assert join["event"] == "phx_join"
    with pytest.raises(SusqRealtimeError):
        session.join("user:private", "318")


@pytest.mark.parametrize(
    "field,value",
    [
        ("supabaseUrl", "https://evil.invalid"),
        ("supabaseUrl", "https://realtime.thesuper.market.evil.invalid"),
        ("supabaseUrl", "http://realtime.thesuper.market"),
        ("supabaseUrl", "https://realtime.thesuper.market:443"),
        ("supabaseUrl", "https://realtime.thesuper.market?secret=bad"),
        ("supabaseUrl", "https://user:pass@realtime.thesuper.market"),
        ("supabaseUrl", "https://realtime.thesuper.market/path"),
        ("supabaseUrl", "https://test.supabase.co:443"),
        ("supabaseUrl", "http://test.supabase.co"),
        ("supabaseUrl", "https://test.supabase.co?secret=bad"),
        ("supabaseUrl", 1),
        ("expiresAt", "2026-10-01"),
        ("expiresAt", 1),
        ("token", "bad\nheader"),
        ("extra", True),
    ],
)
def test_token_schema_and_connection_destination_fail_closed(field: str, value: object) -> None:
    raw = session_payload()
    raw[field] = value
    with pytest.raises(SusqRealtimeError):
        RealtimeSession.parse(json.dumps(raw).encode())


def test_only_documented_token_post_and_scoped_identity_get(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def read(request: Any) -> bytes:
        calls.append((request.full_url, request.get_method()))
        assert request.get_header("Authorization") == "Bearer synthetic-credential"
        if request.get_method() == "POST":
            return json.dumps(session_payload()).encode()
        return json.dumps(
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "slug": "midterm-elections",
                "myBalance": 100000,
            }
        ).encode()

    monkeypatch.setattr("susqali.adapters.susq.realtime._read_authorized", read)
    credential = ApiCredential("synthetic-credential")
    mint_realtime_session(credential)
    assert (
        tournament_identity(credential, "midterm-elections")
        == "00000000-0000-0000-0000-000000000001"
    )
    assert calls == [
        ("https://sig.thesuper.market/api/v1/realtime/token", "POST"),
        ("https://sig.thesuper.market/api/v1/tournaments/midterm-elections", "GET"),
    ]
    with pytest.raises(SusqRealtimeError):
        tournament_identity(credential, "../orders")


@pytest.mark.parametrize(
    "raw",
    [
        b"{}",
        b"[]",
        b'{"slug":"midterm-elections","id":"bad"}',
        b'{"slug":"wrong","id":"00000000-0000-0000-0000-000000000001"}',
    ],
)
def test_identity_bootstrap_rejects_wrong_scope(
    monkeypatch: pytest.MonkeyPatch, raw: bytes
) -> None:
    monkeypatch.setattr("susqali.adapters.susq.realtime._read_authorized", lambda _: raw)
    with pytest.raises(SusqRealtimeError):
        tournament_identity(ApiCredential("synthetic"), "midterm-elections")


@pytest.mark.parametrize("failure", ["large", "network", "http", "status"])
def test_token_http_boundary_has_bounded_responses_and_redacted_errors(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    import urllib.error
    from email.message import Message
    from unittest.mock import MagicMock

    opener = MagicMock()
    if failure == "network":
        opener.open.side_effect = OSError("private-network-detail")
    elif failure == "http":
        opener.open.side_effect = urllib.error.HTTPError(
            "secret-url", 403, "private-http-detail", Message(), None
        )
    else:
        response = opener.open.return_value.__enter__.return_value
        response.status = 503 if failure == "status" else 200
        response.read.return_value = b"x" * 1000001 if failure == "large" else b"{}"
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: opener)
    with pytest.raises(SusqRealtimeError) as error:
        mint_realtime_session(ApiCredential("synthetic"))
    assert "private-" not in str(error.value) and "secret-url" not in str(error.value)


def test_venue_realtime_domain_uses_minted_session_without_exposing_credentials() -> None:
    raw = session_payload()
    raw["supabaseUrl"] = "https://realtime.thesuper.market"
    session = RealtimeSession.parse(json.dumps(raw).encode())
    assert session.websocket_url().startswith(
        "wss://realtime.thesuper.market/realtime/v1/websocket?"
    )
    assert "synthetic-jwt" not in repr(session)
    assert "synthetic-publishable" not in repr(session)
