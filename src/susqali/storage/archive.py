"""Local verified compressed journal bundles; no upload or cloud mutation."""

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

from susqali.simulation.recorded import _unique, load_bot_recording
from susqali.storage.capture_context import decode_context, verify_context_replay
from susqali.storage.live import JournalError, LiveJournal
from susqali.storage.source import SourceJournal

LIMIT = 50_000_000
FILES = {"journal.sqlite3", "events.jsonl", "manifest.json"}


def archive_journal(
    source: Path,
    destination: Path,
    *,
    source_evidence: Path | None = None,
    context: bytes | None = None,
) -> str:
    if not source.is_file():
        raise JournalError("archive_source_missing")
    journal = LiveJournal(source)
    count, chain = journal.verify()
    try:
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            work = Path(directory)
            journal.backup(work / "journal.sqlite3")
            journal.export(work / "events.jsonl")
            source_info: dict[str, object] = {}
            members = FILES - {"manifest.json"}
            if source_evidence is not None:
                if not source_evidence.is_file() or source_evidence.is_symlink():
                    raise JournalError("archive_source_evidence_missing")
                evidence = SourceJournal(source_evidence)
                source_count, source_chain = evidence.verify()
                evidence.backup(work / "source.sqlite3")
                members = members | {"source.sqlite3"}
                source_info = {"source_records": source_count, "source_chain_sha256": source_chain}
            payloads = {name: (work / name).read_bytes() for name in members}
            if context is not None:
                decode_context(context)
                verify_context_replay(context, journal.events())
                payloads["context.json"] = context
            if sum(map(len, payloads.values())) > LIMIT:
                raise JournalError("archive_size_limit")
            manifest = {
                "schema_version": 3 if context is not None else (2 if source_info else 1),
                **source_info,
                "events": count,
                "chain_sha256": chain,
                "sha256": {
                    name: hashlib.sha256(payload).hexdigest() for name, payload in payloads.items()
                },
            }
            descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for name, payload in payloads.items():
                        archive.writestr(name, payload)
                    archive.writestr("manifest.json", json.dumps(manifest, sort_keys=True))
                output.flush()
                os.fsync(output.fileno())
            # Verify actual compressed bytes and restored chain before success.
            restore_archive(destination, work / "verified")
        return hashlib.sha256(destination.read_bytes()).hexdigest()
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError):
        raise JournalError("archive_failed") from None


def restore_archive(source: Path, destination: Path) -> tuple[int, str]:
    try:
        if destination.exists() or source.stat().st_size > LIMIT:
            raise JournalError("restore_destination_or_size_invalid")
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if (
                len(entries) not in (3, 4, 5)
                or {entry.filename for entry in entries}
                not in (
                    FILES,
                    FILES | {"source.sqlite3"},
                    FILES | {"context.json"},
                    FILES | {"source.sqlite3", "context.json"},
                )
                or len({entry.filename for entry in entries}) != len(entries)
                or sum(entry.file_size for entry in entries) > LIMIT
                or any(entry.flag_bits & 1 for entry in entries)
            ):
                raise JournalError("archive_schema_invalid")
            payloads = {entry.filename: archive.read(entry.filename) for entry in entries}
        manifest = json.loads(payloads.pop("manifest.json"), object_pairs_hook=_unique)
        extended = "source.sqlite3" in payloads
        contextual = "context.json" in payloads
        expected_fields = {"schema_version", "events", "chain_sha256", "sha256"}
        if extended:
            expected_fields |= {"source_records", "source_chain_sha256"}
        if (
            not isinstance(manifest, dict)
            or set(manifest) != expected_fields
            or type(manifest["schema_version"]) is not int
            or manifest["schema_version"] != (3 if contextual else (2 if extended else 1))
            or type(manifest["events"]) is not int
            or manifest["events"] <= 0
            or manifest["sha256"]
            != {name: hashlib.sha256(payload).hexdigest() for name, payload in payloads.items()}
        ):
            raise JournalError("archive_checksum_invalid")
        destination.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, payload in payloads.items():
            descriptor = os.open(destination / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
        journal = LiveJournal(destination / "journal.sqlite3")
        verified = journal.verify()
        if verified != (manifest["events"], manifest["chain_sha256"]):
            raise JournalError("restored_chain_conflict")
        exported, _ = load_bot_recording(destination / "events.jsonl")
        if exported != journal.events():
            raise JournalError("restored_export_conflict")
        if extended:
            if type(manifest["source_records"]) is not int or manifest["source_records"] < 0:
                raise JournalError("source_manifest_invalid")
            if SourceJournal(destination / "source.sqlite3").verify() != (
                manifest["source_records"],
                manifest["source_chain_sha256"],
            ):
                raise JournalError("restored_source_conflict")
        if contextual:
            verify_context_replay(payloads["context.json"], journal.events())
        return verified
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, TypeError, KeyError):
        raise JournalError("restore_failed") from None
