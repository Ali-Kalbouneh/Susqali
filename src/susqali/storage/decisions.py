"""Private FULL-synchronous decision journal, verified replay and snapshot backup."""

import hashlib
import os
import re
import sqlite3
from contextlib import closing
from itertools import pairwise
from pathlib import Path

from susqali.finance.recording import (
    DecisionRecordingError,
    RuntimeEvaluation,
    decode_evaluation,
    encode_evaluation,
)


class DecisionJournalError(RuntimeError):
    pass


class DecisionJournal:
    """Bounded journal pinned to one executing code revision.

    Checksums detect damaged records; they do not authenticate model/mapping
    approval. Account values remain private and are never part of public capture
    archives. Opening a journal from a different engine revision is refused.
    """

    def __init__(
        self,
        path: Path,
        *,
        code_revision: str,
        maximum_records: int = 1000,
        maximum_bytes: int = 500_000_000,
    ) -> None:
        if (
            str(path) in ("", ":memory:")
            or path.is_symlink()
            or not isinstance(code_revision, str)
            or re.fullmatch("[a-f0-9]{40}", code_revision) is None
            or type(maximum_records) is not int
            or not 1 <= maximum_records <= 10000
            or type(maximum_bytes) is not int
            or not 10000 <= maximum_bytes <= 2_000_000_000
        ):
            raise DecisionJournalError("decision_journal_policy_invalid")
        self.path, self.code_revision = path, code_revision
        self.maximum_records, self.maximum_bytes = maximum_records, maximum_bytes
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Create privately before SQLite opens it (including its WAL).
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            os.close(descriptor)
            os.chmod(path, 0o600)
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS decision_events (revision INTEGER PRIMARY KEY, "
                    "payload BLOB NOT NULL, prior TEXT NOT NULL, digest TEXT NOT NULL)"
                )
            self.replay()
        except (OSError, sqlite3.Error, DecisionRecordingError):
            raise DecisionJournalError("decision_journal_unavailable") from None

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        try:
            connection.execute("PRAGMA synchronous=FULL")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def _chain(self, connection: sqlite3.Connection) -> tuple[tuple[bytes, ...], str]:
        if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise DecisionJournalError("decision_journal_integrity_failure")
        prior = "0" * 64
        payloads: list[bytes] = []
        rows = connection.execute(
            "SELECT revision,payload,prior,digest FROM decision_events ORDER BY revision"
        )
        for revision, payload, previous, digest in rows:
            if (
                type(revision) is not int
                or revision != len(payloads) + 1
                or previous != prior
                or type(payload) is not bytes
                or hashlib.sha256(prior.encode() + payload).hexdigest() != digest
                or len(payloads) >= self.maximum_records
            ):
                raise DecisionJournalError("decision_journal_chain_invalid")
            payloads.append(payload)
            prior = digest
        return tuple(payloads), prior

    def _verified(
        self, connection: sqlite3.Connection
    ) -> tuple[tuple[RuntimeEvaluation, ...], str]:
        payloads, prior = self._chain(connection)
        records = tuple(
            decode_evaluation(payload, code_revision=self.code_revision) for payload in payloads
        )
        if any(
            left.inputs.evaluated_at > right.inputs.evaluated_at
            for left, right in pairwise(records)
        ):
            raise DecisionJournalError("decision_journal_time_regressed")
        return records, prior

    def record(self, evaluation: RuntimeEvaluation) -> None:
        """Runtime callback: returns only after a verified durable commit."""
        try:
            payload = encode_evaluation(evaluation, code_revision=self.code_revision)
            size = sum(
                path.stat().st_size
                for path in (self.path, Path(str(self.path) + "-wal"))
                if path.exists()
            )
            if size + len(payload) > self.maximum_bytes:
                raise DecisionJournalError("decision_journal_capacity_exceeded")
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                payloads, prior = self._chain(connection)
                if len(payloads) >= self.maximum_records:
                    raise DecisionJournalError("decision_journal_capacity_exceeded")
                # Startup/replay checks every decision. Append rechecks the
                # complete checksum chain and replays its tail, avoiding repeated
                # financial recalculation of the whole run before each send.
                if payloads:
                    previous = decode_evaluation(payloads[-1], code_revision=self.code_revision)
                    if evaluation.inputs.evaluated_at < previous.inputs.evaluated_at:
                        raise DecisionJournalError("decision_journal_time_regressed")
                digest = hashlib.sha256(prior.encode() + payload).hexdigest()
                connection.execute(
                    "INSERT INTO decision_events VALUES (?,?,?,?)",
                    (len(payloads) + 1, payload, prior, digest),
                )
                connection.execute("COMMIT")
        except (OSError, sqlite3.Error, DecisionRecordingError):
            raise DecisionJournalError("decision_journal_write_failed") from None

    def replay(self) -> tuple[tuple[RuntimeEvaluation, ...], str]:
        """Read only: never create a missing database or modify its records."""
        try:
            with closing(
                sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as conn:
                conn.execute("BEGIN")
                return self._verified(conn)
        except (OSError, sqlite3.Error, DecisionRecordingError):
            raise DecisionJournalError("decision_journal_replay_failed") from None

    def backup(self, destination: Path) -> str:
        """Create a private, new snapshot and verify its exact saved decisions."""
        if destination.exists() or destination.is_symlink():
            raise DecisionJournalError("decision_backup_destination_exists")
        try:
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
            with (
                closing(self._connect()) as source,
                closing(sqlite3.connect(destination)) as target,
            ):
                source.execute("BEGIN")
                expected = self._verified(source)
                source.backup(target)
            restored = DecisionJournal(
                destination,
                code_revision=self.code_revision,
                maximum_records=self.maximum_records,
                maximum_bytes=self.maximum_bytes,
            )
            if restored.replay() != expected:
                raise DecisionJournalError("decision_backup_verification_failed")
            with destination.open("rb") as snapshot:
                os.fsync(snapshot.fileno())
            return hashlib.sha256(destination.read_bytes()).hexdigest()
        except (OSError, sqlite3.Error, DecisionRecordingError):
            raise DecisionJournalError("decision_backup_failed") from None
