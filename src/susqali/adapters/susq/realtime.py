"""Documented token mint and private tournament channel; no trading requests."""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlencode, urlsplit

from susqali.adapters.public_http import _NoRedirect
from susqali.adapters.susq.readonly import _load
from susqali.domain.values import utc
from susqali.operations.secrets import ApiCredential


class SusqRealtimeError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RealtimeSession:
    token: ApiCredential = field(repr=False)
    anon_key: ApiCredential = field(repr=False)
    supabase_url: str = field(repr=False)
    expires_at: datetime

    @classmethod
    def parse(cls, raw: bytes) -> RealtimeSession:
        try:
            data = _load(raw)
            if not isinstance(data, dict) or set(data) != {
                "token",
                "anonKey",
                "supabaseUrl",
                "expiresAt",
                "channels",
            }:
                raise ValueError
            base = data["supabaseUrl"]
            if not isinstance(base, str):
                raise ValueError
            url = urlsplit(base)
            if (
                url.scheme != "https"
                or url.hostname is None
                or (
                    re.fullmatch(r"[a-z0-9-]+\.supabase\.co", url.hostname) is None
                    and url.hostname != "realtime.thesuper.market"
                )
                or url.username is not None
                or url.password is not None
                or url.port is not None
                or url.path not in ("", "/")
                or url.query
                or url.fragment
            ):
                raise ValueError
            if not isinstance(data["expiresAt"], str):
                raise ValueError
            expires = utc(datetime.fromisoformat(data["expiresAt"].replace("Z", "+00:00")))
            return cls(
                ApiCredential(data["token"]),
                ApiCredential(data["anonKey"]),
                base.rstrip("/"),
                expires,
            )
        except (ValueError, TypeError):
            raise SusqRealtimeError("invalid_realtime_session") from None

    def websocket_url(self) -> str:
        return (
            self.supabase_url.replace("https://", "wss://", 1)
            + "/realtime/v1/websocket?"
            + urlencode({"apikey": self.anon_key.value, "vsn": "1.0.0"})
        )

    def join(self, tournament_id: str, market_id: str) -> dict[str, object]:
        if (
            re.fullmatch(r"[a-f0-9-]{36}", tournament_id) is None
            or re.fullmatch(r"[0-9]{1,20}", market_id) is None
        ):
            raise SusqRealtimeError("invalid_tournament_topic")
        return {
            "topic": f"realtime:tournament:{tournament_id}:market:{market_id}",
            "event": "phx_join",
            "ref": "1",
            "join_ref": "1",
            "payload": {
                "config": {
                    "private": True,
                    "broadcast": {"ack": False, "self": False},
                    "presence": {"enabled": False},
                    "postgres_changes": [],
                },
                "access_token": self.token.value,
            },
        }


def _read_authorized(request: urllib.request.Request) -> bytes:
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=10) as response:
            raw = response.read(1_000_001)
            if not isinstance(raw, bytes) or response.status != 200 or len(raw) > 1_000_000:
                raise SusqRealtimeError("unusable_realtime_bootstrap")
            return raw
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        raise SusqRealtimeError(f"realtime_bootstrap_http_{status}") from None
    except (OSError, urllib.error.URLError):
        raise SusqRealtimeError("realtime_bootstrap_unavailable") from None


def mint_realtime_session(credential: ApiCredential) -> RealtimeSession:
    request = urllib.request.Request(
        "https://sig.thesuper.market/api/v1/realtime/token",
        data=b"{}",
        headers={"Authorization": "Bearer " + credential.value, "Content-Type": "application/json"},
        method="POST",
    )
    return RealtimeSession.parse(_read_authorized(request))


def tournament_identity(credential: ApiCredential, slug: str) -> str:
    if re.fullmatch(r"[a-z0-9-]{1,100}", slug) is None:
        raise SusqRealtimeError("invalid_tournament_slug")
    raw = _read_authorized(
        urllib.request.Request(
            f"https://sig.thesuper.market/api/v1/tournaments/{slug}",
            headers={"Authorization": "Bearer " + credential.value},
            method="GET",
        )
    )
    try:
        data = _load(raw)
        if not isinstance(data, dict) or data.get("slug") != slug:
            raise ValueError
        identifier = data.get("id")
        if not isinstance(identifier, str) or re.fullmatch(r"[a-f0-9-]{36}", identifier) is None:
            raise ValueError
        return identifier
    except (ValueError, TypeError):
        raise SusqRealtimeError("invalid_tournament_identity") from None
