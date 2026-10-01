"""Explicit AWS CLI secret read; no secret values in argv, repr or error output."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field


class SecretReadError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ApiCredential:
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or re.fullmatch(r"[!-~]{1,4096}", self.value) is None:
            raise SecretReadError("invalid_api_credential")


def load_aws_secret_text(
    *, secret_name: str, field_name: str, profile: str | None, region: str, executable: str = "aws"
) -> str:
    """Retrieve only the user-selected secret/JSON field using existing login."""
    for value in (secret_name, field_name, region, *((profile,) if profile is not None else ())):
        if not isinstance(value, str) or not value or value.startswith("-") or len(value) > 256:
            raise SecretReadError("invalid_secret_reference")
    try:
        completed = subprocess.run(
            [
                executable,
                "secretsmanager",
                "get-secret-value",
                "--secret-id",
                secret_name,
                *(["--profile", profile] if profile is not None else []),
                "--region",
                region,
                "--output",
                "json",
                "--no-cli-pager",
                "--no-cli-auto-prompt",
                "--cli-connect-timeout",
                "10",
                "--cli-read-timeout",
                "10",
            ],
            capture_output=True,
            check=False,
            timeout=30,
        )
        if completed.returncode != 0:
            raise SecretReadError("secret_read_failed")
        if len(completed.stdout) > 100_000:
            raise SecretReadError("secret_response_too_large")
        envelope = json.loads(completed.stdout)
        secret = json.loads(envelope["SecretString"])
        value = secret[field_name]
        if not isinstance(value, str) or not 1 <= len(value) <= 65536:
            raise SecretReadError("secret_field_unavailable")
        return value
    except SecretReadError:
        raise
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        raise SecretReadError("secret_field_unavailable") from None


def load_aws_api_credential(
    *, secret_name: str, field_name: str, profile: str | None, region: str, executable: str = "aws"
) -> ApiCredential:
    """Load an HTTP header credential; reject control characters and spaces."""
    return ApiCredential(
        load_aws_secret_text(
            secret_name=secret_name,
            field_name=field_name,
            profile=profile,
            region=region,
            executable=executable,
        )
    )
