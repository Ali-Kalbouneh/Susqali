import json
import subprocess
from typing import Any

import pytest

from susqali.operations.secrets import ApiCredential, SecretReadError, load_aws_api_credential


def load() -> ApiCredential:
    return load_aws_api_credential(
        secret_name="test/project", field_name="value", profile="test", region="us-east-2"
    )


def test_secret_stays_in_memory_and_is_not_in_argv_or_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert "synthetic-test-value" not in argv
        assert kwargs["capture_output"] is True and kwargs["check"] is False
        assert kwargs["timeout"] == 30
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"SecretString": '{"value":"synthetic-test-value"}'}).encode(), b""
        )

    monkeypatch.setattr(subprocess, "run", run)
    credential = load()
    assert credential.value == "synthetic-test-value"
    assert "synthetic-test-value" not in repr(credential)


@pytest.mark.parametrize(
    "status,body",
    [
        (1, b"private error"),
        (0, b"{}"),
        (0, b"[]"),
        (0, b"not-json"),
        (0, b"x" * 100001),
        (0, b'{"SecretString":"{}"}'),
    ],
)
def test_secret_failures_emit_only_fixed_classifications(
    monkeypatch: pytest.MonkeyPatch, status: int, body: bytes
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, status, body, b"private error"),
    )
    with pytest.raises(SecretReadError) as error:
        load()
    assert "private error" not in str(error.value)


@pytest.mark.parametrize("value", ["", "line\nbreak", "space value", "x" * 4097])
def test_invalid_credentials_are_rejected_without_echo(value: str) -> None:
    with pytest.raises(SecretReadError, match="invalid_api_credential"):
        ApiCredential(value)


def test_invalid_reference_and_cli_failure_are_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SecretReadError):
        load_aws_api_credential(secret_name="--debug", field_name="v", profile="p", region="r")

    def fail(*a: object, **k: object) -> None:
        raise subprocess.TimeoutExpired("private error", 30)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(SecretReadError, match="secret_field_unavailable"):
        load()
