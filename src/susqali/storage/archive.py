"""Local verified compressed journal bundles; no upload or cloud mutation."""

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

from susqali.simulation.recorded import _unique, load_bot_recording
from susqali.storage.live import JournalError, LiveJournal

LIMIT = 50_000_000
FILES = {"journal.sqlite3", "events.jsonl", "manifest.json"}


def archive_journal(source: Path, destination: Path) -> str:
    if not source.is_file():
        raise JournalError("archive_source_missing")
    journal = LiveJournal(source)
    count, chain = journal.verify()
    try:
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            work = Path(directory)
            journal.backup(work / "journal.sqlite3")
            journal.export(work / "events.jsonl")
            payloads = {name: (work / name).read_bytes() for name in FILES - {"manifest.json"}}
            if sum(map(len, payloads.values())) > LIMIT:
                raise JournalError("archive_size_limit")
            manifest = {
                "schema_version": 1,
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
                len(entries) != 3
                or {entry.filename for entry in entries} != FILES
                or sum(entry.file_size for entry in entries) > LIMIT
                or any(entry.flag_bits & 1 for entry in entries)
            ):
                raise JournalError("archive_schema_invalid")
            payloads = {name: archive.read(name) for name in FILES}
        manifest = json.loads(payloads.pop("manifest.json"), object_pairs_hook=_unique)
        if (
            not isinstance(manifest, dict)
            or set(manifest) != {"schema_version", "events", "chain_sha256", "sha256"}
            or type(manifest["schema_version"]) is not int
            or manifest["schema_version"] != 1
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
        return verified
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, TypeError, KeyError):
        raise JournalError("restore_failed") from None
