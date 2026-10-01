"""Privacy-bounded archived policy and segment links for exact shadow replay."""

import json
import re

from susqali.app.captured_shadow import replay_captured
from susqali.operations.research_config import research_config_from_snapshot
from susqali.simulation.recorded import RecordedEvent, _unique
from susqali.storage.live import JournalError

FIELDS = {
    "segment",
    "previous_segment",
    "research_policy",
    "research_config_hash",
    "replay_configuration_sha256",
    "blocked_shadow_sha256",
    "hypothetical_account",
}


def capture_context(summary: dict[str, object]) -> bytes:
    """Project known fields only; never archive generic diagnostics or account data."""
    try:
        raw = json.dumps(
            {"schema_version": 1, **{key: summary[key] for key in FIELDS}},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        decode_context(raw)
        return raw
    except (ValueError, TypeError, KeyError):
        raise JournalError("capture_context_invalid") from None


def decode_context(raw: bytes) -> dict[str, object]:
    try:
        if len(raw) > 65536:
            raise ValueError
        value = json.loads(raw, object_pairs_hook=_unique)
        if (
            not isinstance(value, dict)
            or set(value) != FIELDS | {"schema_version"}
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
            or value["hypothetical_account"] is not True
        ):
            raise ValueError
        segment, previous = value["segment"], value["previous_segment"]
        if (
            not isinstance(segment, str)
            or re.fullmatch("[a-f0-9]{32}", segment) is None
            or (
                previous is not None
                and (
                    not isinstance(previous, str)
                    or re.fullmatch("[a-f0-9]{32}", previous) is None
                    or previous == segment
                )
            )
        ):
            raise ValueError
        for key in ("research_config_hash", "replay_configuration_sha256", "blocked_shadow_sha256"):
            if not isinstance(value[key], str) or re.fullmatch("[a-f0-9]{64}", value[key]) is None:
                raise ValueError
        config = research_config_from_snapshot(value["research_policy"])
        if config.config_hash != value["research_config_hash"]:
            raise ValueError
        return value
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise JournalError("capture_context_invalid") from None


def verify_context_replay(raw: bytes, events: tuple[RecordedEvent, ...]) -> None:
    context = decode_context(raw)
    replay = replay_captured(events, research_config_from_snapshot(context["research_policy"]))
    if (
        replay.digest() != context["blocked_shadow_sha256"]
        or replay.config_hash != context["replay_configuration_sha256"]
        or replay.orders_submitted != 0
    ):
        raise JournalError("capture_context_replay_conflict")
