"""Atomic non-sensitive progress and fail-closed local heartbeat checks."""

import json
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from susqali.domain.values import utc
from susqali.storage.live import JournalError


def write_health(directory: Path, *, at: datetime, events: int, segment: str) -> None:
    payload = json.dumps(
        {
            "schema_version": 1,
            "last_segment_at": utc(at).isoformat(),
            "events": events,
            "segment": segment,
            "shadow_ready": False,
            "order_submission_available": False,
        },
        sort_keys=True,
    ).encode()
    temporary = directory / f".health-{uuid4().hex}.tmp"
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, directory / "health.json")
    except OSError:
        raise JournalError("health_write_failed") from None


def check_health(
    directory: Path,
    *,
    at: datetime,
    maximum_age_seconds: int = 180,
    minimum_free_bytes: int = 1_000_000_000,
) -> dict[str, object]:
    try:
        with (directory / "health.json").open("rb") as source:
            payload = source.read(4097)
        if len(payload) > 4096:
            raise ValueError
        raw = json.loads(payload)
        if (
            not isinstance(raw, dict)
            or set(raw)
            != {
                "schema_version",
                "last_segment_at",
                "events",
                "segment",
                "shadow_ready",
                "order_submission_available",
            }
            or type(raw["schema_version"]) is not int
            or raw["schema_version"] != 1
            or type(raw["events"]) is not int
            or raw["events"] <= 0
            or raw["shadow_ready"] is not False
            or raw["order_submission_available"] is not False
            or not isinstance(raw["last_segment_at"], str)
        ):
            raise ValueError
        age = utc(at) - utc(datetime.fromisoformat(raw["last_segment_at"]))
        healthy = (
            timedelta(0) <= age <= timedelta(seconds=maximum_age_seconds)
            and shutil.disk_usage(directory).free >= minimum_free_bytes
        )
        return {
            "event": "worker_health_checked",
            "healthy": healthy,
            "shadow_ready": False,
            "order_submission_available": False,
        }
    except (OSError, ValueError, TypeError, KeyError):
        return {
            "event": "worker_health_checked",
            "healthy": False,
            "shadow_ready": False,
            "order_submission_available": False,
        }
