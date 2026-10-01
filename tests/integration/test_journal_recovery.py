import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from susqali.app.cli import main
from susqali.storage.archive import archive_journal, restore_archive
from susqali.storage.live import JournalError, LiveJournal
from tests.integration.test_live_journal import event


def test_process_dies_during_transaction_and_committed_data_survives(tmp_path: Path) -> None:
    journal = LiveJournal(tmp_path / "crash.sqlite3")
    journal.append(event())
    script = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute('PRAGMA synchronous=FULL')
c.execute('BEGIN IMMEDIATE')
c.execute("INSERT INTO events VALUES (2,?,?,'bad')", (b'uncommitted', 'bad'))
os._exit(99)
"""
    process = subprocess.run([sys.executable, "-c", script, str(journal.path)], check=False)
    assert process.returncode == 99
    assert LiveJournal(journal.path).events() == (event(),)
    with closing(sqlite3.connect(journal.path, isolation_level=None)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        from dataclasses import replace

        with pytest.raises(JournalError, match="write_failed"):
            journal.append(replace(event(), at=event().at + timedelta(seconds=1)))
        lock.execute("ROLLBACK")
    assert journal.verify()[0] == 1


def test_verified_compressed_archive_restore_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    journal = LiveJournal(tmp_path / "source.sqlite3")
    journal.append(event())
    destination = tmp_path / "capture.zip"
    assert main(["archive-journal", str(journal.path), str(destination)]) == 0
    digest = json.loads(capsys.readouterr().out)["archive_sha256"]
    assert digest == hashlib.sha256(destination.read_bytes()).hexdigest()
    assert destination.stat().st_mode & 0o777 == 0o600
    restored = tmp_path / "restored"
    assert main(["restore-journal", str(destination), str(restored)]) == 0
    assert json.loads(capsys.readouterr().out)["chain_sha256"] == journal.verify()[1]
    assert LiveJournal(restored / "journal.sqlite3").events() == journal.events()
    with pytest.raises(JournalError):
        restore_archive(destination, restored)
    with pytest.raises(JournalError):
        archive_journal(journal.path, destination)
    with pytest.raises(JournalError):
        archive_journal(tmp_path / "missing", tmp_path / "unused.zip")
    with pytest.raises(JournalError):
        archive_journal(journal.path, tmp_path / "missing" / "unused.zip")
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize(
    "fault",
    [
        "traversal",
        "corrupt_checksum",
        "bad_chain",
        "different_export",
        "malformed",
        "duplicate_json",
    ],
)
def test_archive_tamper_path_and_replay_mismatch_rejected(tmp_path: Path, fault: str) -> None:
    journal = LiveJournal(tmp_path / "source.sqlite3")
    journal.append(event())
    original = tmp_path / "original.zip"
    archive_journal(journal.path, original)
    with zipfile.ZipFile(original) as archive:
        payloads = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(payloads["manifest.json"])
    if fault == "traversal":
        payloads["../journal.sqlite3"] = payloads.pop("journal.sqlite3")
    elif fault == "corrupt_checksum":
        payloads["events.jsonl"] += b"bad"
    elif fault == "bad_chain":
        manifest["chain_sha256"] = "0" * 64
    elif fault == "different_export":
        exported = json.loads(payloads["events.jsonl"])
        exported["event_id"] = "different"
        payloads["events.jsonl"] = json.dumps(exported).encode() + b"\n"
        manifest["sha256"]["events.jsonl"] = hashlib.sha256(payloads["events.jsonl"]).hexdigest()
    if fault == "malformed":
        payloads["manifest.json"] = b"{}"
    elif fault == "duplicate_json":
        payloads["manifest.json"] = b'{"schema_version":1,"schema_version":1}'
    else:
        payloads["manifest.json"] = json.dumps(manifest).encode()
    target = tmp_path / "tampered.zip"
    with zipfile.ZipFile(target, "w") as archive:
        for name, payload in payloads.items():
            archive.writestr(name, payload)
    with pytest.raises(JournalError):
        restore_archive(target, tmp_path / "restored")
    assert not (tmp_path / "journal.sqlite3").exists()


def test_symlink_journal_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "journal.sqlite3"
    LiveJournal(source)
    alias = tmp_path / "alias.sqlite3"
    os.symlink(source, alias)
    with pytest.raises(JournalError):
        LiveJournal(alias)
