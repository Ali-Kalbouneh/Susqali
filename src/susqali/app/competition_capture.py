"""Bounded rotating, private whole-competition source evidence."""

import hashlib
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from susqali.storage.live import JournalError
from susqali.storage.source import SourceJournal


class CompetitionSourceCapture:
    """Called off the event loop; commit each input before its book is applied.

    Rotation keeps sockets open. Metadata pins code, tournament and registry;
    records retain venue identities without inventing missing election metadata.
    This preserves received sanitized inputs, not the venue's dropped history.
    """

    def __init__(
        self, directory: Path, *, code_revision: str, registry_hash: str, tournament_id: str
    ) -> None:
        if (
            directory.is_symlink()
            or re.fullmatch(r"[a-f0-9]{40}", code_revision) is None
            or re.fullmatch(r"[a-f0-9]{64}", registry_hash) is None
            or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", tournament_id) is None
        ):
            raise JournalError("competition_capture_policy_invalid")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory = directory
        self.provenance = {
            "schema_version": 1,
            "code_revision": code_revision,
            "registry_sha256": registry_hash,
            "tournament_id": tournament_id,
            "server_history_complete": False,
            "mapping_approved": False,
            "order_submission_available": False,
        }
        self.lock = threading.Lock()
        self.records = self.segments = 0
        self.segment_records = self.segment_bytes = 0
        self.opened = time.monotonic()
        self.journal: SourceJournal | None = None
        self.closed = False

    def append(
        self, kind: str, raw: str | bytes, at: datetime, identifier: str, connection: int
    ) -> None:
        with self.lock:
            if self.closed:
                raise JournalError("competition_capture_closed")
            if shutil.disk_usage(self.directory).free < 1_000_000_000:
                raise JournalError("competition_capture_disk_reserve")
            if self.journal is not None and (
                self.segment_records >= 1000
                or self.segment_bytes >= 5_000_000
                or time.monotonic() - self.opened >= 60
            ):
                self._finish()
            if self.journal is None:
                if self.segments >= 10000:
                    raise JournalError("competition_capture_segment_limit")
                self.journal = SourceJournal(
                    self.directory / f"competition-source-{uuid4().hex}.sqlite3"
                )
                self.segment_records = self.segment_bytes = 0
                self.opened = time.monotonic()
                # Persist provenance before the first input, including on crash.
                self._metadata(self.journal.path.with_suffix(".provenance.json"), self.provenance)
            self.journal.append_scoped(kind, raw, at, identifier, connection)
            self.segment_records += 1
            self.segment_bytes += len(raw.encode() if isinstance(raw, str) else raw)
            self.records += 1

    @staticmethod
    def _metadata(path: Path, payload: dict[str, object]) -> None:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                json.dump(payload, target, sort_keys=True)
                target.flush()
                os.fsync(target.fileno())
        except OSError:
            raise JournalError("competition_capture_metadata_failed") from None

    def _finish(self) -> None:
        if self.journal is None:
            return
        count, chain = self.journal.verify()
        if count != self.segment_records:
            raise JournalError("competition_capture_count_conflict")
        self._metadata(
            self.journal.path.with_suffix(".complete.json"),
            {**self.provenance, "source_records": count, "source_chain_sha256": chain},
        )
        self.segments += 1
        self.journal = None

    def finish(self) -> dict[str, object]:
        with self.lock:
            if not self.closed:
                self._finish()
                self.closed = True
            return {
                "source_records": self.records,
                "source_segments": self.segments,
                "source_provenance_sha256": hashlib.sha256(
                    json.dumps(self.provenance, sort_keys=True).encode()
                ).hexdigest(),
                "server_history_complete": False,
                "canonical_replay_connected": False,
                "order_submission_available": False,
            }
