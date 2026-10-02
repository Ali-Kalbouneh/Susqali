"""Privacy-bounded archived policy and segment links for exact shadow replay."""

import json
import re
from dataclasses import dataclass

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
PROVENANCE_FIELDS = {"code_revision", "registry_sha256", "tournament_id", "reference_market_ids"}


@dataclass(frozen=True, slots=True)
class CaptureProvenance:
    code_revision: str
    registry_sha256: str
    tournament_id: str
    reference_market_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.code_revision, str)
            or re.fullmatch(r"[a-f0-9]{40}", self.code_revision) is None
            or not isinstance(self.registry_sha256, str)
            or re.fullmatch(r"[a-f0-9]{64}", self.registry_sha256) is None
            or not isinstance(self.tournament_id, str)
            or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", self.tournament_id)
            is None
            or not isinstance(self.reference_market_ids, tuple)
            or not 1 <= len(self.reference_market_ids) <= 237
            or any(
                not isinstance(identifier, str)
                or re.fullmatch(r"[1-9][0-9]{0,19}", identifier) is None
                for identifier in self.reference_market_ids
            )
            or len(set(self.reference_market_ids)) != len(self.reference_market_ids)
        ):
            raise JournalError("capture_provenance_invalid")

    def public_summary(self) -> dict[str, object]:
        return {
            "code_revision": self.code_revision,
            "registry_sha256": self.registry_sha256,
            "tournament_id": self.tournament_id,
            "reference_market_ids": list(self.reference_market_ids),
        }


def capture_context(summary: dict[str, object]) -> bytes:
    """Project known fields only; never archive generic diagnostics or account data."""
    try:
        version = 2 if "code_revision" in summary else 1
        fields = FIELDS | PROVENANCE_FIELDS if version == 2 else FIELDS
        raw = json.dumps(
            {"schema_version": version, **{key: summary[key] for key in fields}},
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
        version = value.get("schema_version") if isinstance(value, dict) else None
        fields = FIELDS | PROVENANCE_FIELDS if version == 2 else FIELDS
        if (
            not isinstance(value, dict)
            or set(value) != fields | {"schema_version"}
            or type(value["schema_version"]) is not int
            or value["schema_version"] not in (1, 2)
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
        if version == 2:
            identifiers = value["reference_market_ids"]
            if (
                not all(
                    isinstance(value[key], str)
                    for key in PROVENANCE_FIELDS - {"reference_market_ids"}
                )
                or not isinstance(identifiers, list)
                or not all(isinstance(identifier, str) for identifier in identifiers)
            ):
                raise ValueError
            CaptureProvenance(
                value["code_revision"],
                value["registry_sha256"],
                value["tournament_id"],
                tuple(identifiers),
            )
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
