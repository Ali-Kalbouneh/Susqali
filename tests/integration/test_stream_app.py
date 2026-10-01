import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from susqali.adapters.streaming import StreamResult
from susqali.app.cli import main
from susqali.app.streams import probe_streams
from susqali.operations.secrets import ApiCredential, SecretReadError
from tests.unit.test_stream_auth import pem


def test_application_loads_only_named_fields_and_prints_only_health(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    private = pem(ed25519.Ed25519PrivateKey.generate())
    fields: list[str] = []

    def read(**kwargs: Any) -> str:
        fields.append(kwargs["field_name"])
        assert kwargs["secret_name"] == "proj/Susqali"
        return private if kwargs["field_name"] == "Kalshi_API_PRIVATE_KEY" else "synthetic-key-id"

    monkeypatch.setattr("susqali.app.streams.load_aws_secret_text", read)
    monkeypatch.setattr(
        "susqali.app.streams.load_aws_api_credential", lambda **_: ApiCredential("synthetic-susq")
    )
    for venue in ("kalshi", "susq"):
        monkeypatch.setattr(
            f"susqali.app.streams.run_{venue}_stream",
            AsyncMock(return_value=StreamResult(venue, 1, 1, 1, 0, 0, 0, (), None)),
        )
    monkeypatch.setattr(
        "susqali.app.streams.probe_polymarket_stream",
        AsyncMock(return_value=StreamResult("polymarket", 1, 1, 1, 0, 0, 0, (), None)),
    )
    assert main(["probe-streams", "--duration", "1"]) == 0
    output = capsys.readouterr().out
    assert (
        private not in output
        and "synthetic-key-id" not in output
        and "synthetic-susq" not in output
    )
    assert json.loads(output)["order_submission_available"] is False
    assert fields == ["Kalshi_API_KEY_ID", "Kalshi_API_PRIVATE_KEY"]


def test_application_secret_failure_and_bad_duration_are_redacted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(**_: Any) -> str:
        raise SecretReadError("secret_read_failed")

    monkeypatch.setattr("susqali.app.streams.load_aws_secret_text", fail)
    assert main(["probe-streams", "--duration", "1"]) == 2
    assert "secret_read_failed" not in capsys.readouterr().out
    assert main(["probe-streams", "--duration", "0"]) == 2
    capsys.readouterr()
    with pytest.raises(ValueError):
        asyncio.run(
            probe_streams(
                secret_name="unused", profile="unused", region="unused", duration_seconds=301
            )
        )


def test_invalid_private_key_returns_redacted_cli_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "susqali.app.streams.load_aws_secret_text", lambda **_: "synthetic-invalid-private-key"
    )
    assert main(["probe-streams", "--duration", "1"]) == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["event"] == "validation_failed"
    assert "synthetic-invalid-private-key" not in output.out + output.err
