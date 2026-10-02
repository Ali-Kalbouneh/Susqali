import json
import os
import shutil
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.maintain_shadow import aws, backup_latest, feed_health, main, maintain, prune_verified
from susqali.domain.values import Venue
from susqali.operations.health import write_health
from susqali.storage.live import JournalError, JournalSink, LiveJournal
from tests.integration.test_live_journal import event

SEGMENT = "a" * 32
BUCKET = "susqali-shadow-private"


def captured(directory: Path) -> LiveJournal:
    journal = LiveJournal(directory / f"capture-{SEGMENT}.sqlite3")
    sink = JournalSink(journal, SEGMENT)
    quote = event().quote
    assert quote is not None
    for venue in Venue:
        sink.quote(replace(quote, venue=venue), "snapshot")
    journal.backup(directory / f"backup-{SEGMENT}.sqlite3")
    journal.export(directory / f"capture-{SEGMENT}.jsonl")
    write_health(directory, at=event().at, events=6, segment=SEGMENT)
    return journal


class Remote:
    def __init__(self, root: Path, *, corrupt: bool = False) -> None:
        self.root, self.corrupt = root, corrupt
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        if args[:2] == ["s3", "cp"]:
            if args[2].startswith("s3://"):
                shutil.copyfile(self.root / "remote.zip", args[3])
                if self.corrupt:
                    Path(args[3]).write_bytes(b"corrupted remote data")
            else:
                shutil.copyfile(args[2], self.root / "remote.zip")
        elif args[:2] == ["logs", "create-log-stream"]:
            raise JournalError("already_exists")
        return "{}"


def test_remote_restore_and_idempotent_upload_receipt(tmp_path: Path) -> None:
    journal = captured(tmp_path)
    remote = Remote(tmp_path)
    report = maintain(tmp_path, BUCKET, "shadow-logs", at=event().at, runner=remote)
    assert report["archive_verified"] == 1 and report["heartbeat_healthy"] == 1
    assert report["shadow_ready"] is False and report["order_submission_available"] is False
    assert json.loads((tmp_path / f"upload-{SEGMENT}.json").read_bytes())["verified"] is True
    assert (tmp_path / f"upload-{SEGMENT}.json").stat().st_mode & 0o777 == 0o600
    assert journal.verify()[0] == 6
    first_uploads = sum(
        c[:2] == ["s3", "cp"] and not c[2].startswith("s3://") for c in remote.calls
    )
    backup_latest(tmp_path, BUCKET, runner=remote)
    assert (
        sum(c[:2] == ["s3", "cp"] and not c[2].startswith("s3://") for c in remote.calls)
        == first_uploads
    )
    log = json.loads(next(c[-1] for c in remote.calls if c[:2] == ["logs", "put-log-events"]))
    assert json.loads(log[0]["message"])["archive_verified"] == 1


def test_corrupt_remote_restore_never_gets_receipt_or_pruned(tmp_path: Path) -> None:
    journal = captured(tmp_path)
    report = maintain(
        tmp_path, BUCKET, "shadow-logs", at=event().at, runner=Remote(tmp_path, corrupt=True)
    )
    assert report["archive_verified"] == 0 and report["reason"] == "capture_or_backup_unverified"
    assert not (tmp_path / f"upload-{SEGMENT}.json").exists()
    assert (
        prune_verified(
            tmp_path, "b" * 32, BUCKET, runner=Remote(tmp_path), at=event().at + timedelta(days=2)
        )
        == 0
    )
    assert journal.verify()[0] == 6


def test_gap_missing_venue_and_future_quotes_are_unhealthy(tmp_path: Path) -> None:
    journal = captured(tmp_path)
    assert all(feed_health(tmp_path, event().at).values())
    assert not any(feed_health(tmp_path, event().at - timedelta(seconds=1)).values())
    sink = JournalSink(journal, SEGMENT)
    quote = event().quote
    assert quote is not None
    sink.invalidate(Venue.POLYMARKET, quote.venue_market_id, event().market, event().at)
    assert feed_health(tmp_path, event().at)["polymarket"] is False
    assert not any(feed_health(tmp_path, event().at + timedelta(seconds=6)).values())
    assert not any(feed_health(tmp_path / "missing", event().at).values())


def test_only_old_verified_archives_are_pruned_and_source_evidence_is_preserved(
    tmp_path: Path,
) -> None:
    journal = captured(tmp_path)
    backup_latest(tmp_path, BUCKET, runner=Remote(tmp_path))
    receipt = tmp_path / f"upload-{SEGMENT}.json"
    os.utime(receipt, (event().at.timestamp(), event().at.timestamp()))
    source = tmp_path / f"source-{SEGMENT}.jsonl"
    source.write_text("source evidence")
    at = event().at + timedelta(days=2)
    assert prune_verified(tmp_path, "b" * 32, BUCKET, runner=Remote(tmp_path), at=at) == 0
    source.unlink()
    assert prune_verified(tmp_path, SEGMENT, BUCKET, runner=Remote(tmp_path), at=at) == 0
    assert prune_verified(tmp_path, "b" * 32, BUCKET, runner=Remote(tmp_path), at=at) == 4
    assert not journal.path.exists() and receipt.exists()


def test_invalid_scope_stale_health_and_cli_authority_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured(tmp_path)
    remote = Remote(tmp_path)
    with pytest.raises(JournalError):
        maintain(tmp_path, "../other", "logs", at=event().at, runner=remote)
    report = maintain(tmp_path, BUCKET, "logs", at=event().at + timedelta(minutes=4), runner=remote)
    assert report["heartbeat_healthy"] == 0 and report["archive_verified"] == 0
    assert all(c[0] == "logs" for c in remote.calls)
    monkeypatch.setenv("BOT_MODE", "research")
    assert main_args(tmp_path) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "unverified_operation"


def main_args(directory: Path) -> int:
    import sys

    previous = sys.argv
    try:
        sys.argv = [
            "maintain",
            "--directory",
            str(directory),
            "--bucket",
            BUCKET,
            "--log-group",
            "logs",
        ]
        return main()
    finally:
        sys.argv = previous


def test_aws_cli_uses_instance_role_and_redacts_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "sensitive fixture")

    def success(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert args[-3:] == ["--region", "us-east-2", "--no-cli-pager"]
        assert "AWS_SECRET_ACCESS_KEY" not in kwargs["env"]
        assert kwargs["env"]["AWS_SHARED_CREDENTIALS_FILE"] == "/dev/null"
        return subprocess.CompletedProcess(args, 0, "ok")

    monkeypatch.setattr("scripts.maintain_shadow.subprocess.run", success)
    assert aws(["logs", "put-log-events"]) == "ok"

    def failure(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(1, args[0], stderr="sensitive fixture")

    monkeypatch.setattr("scripts.maintain_shadow.subprocess.run", failure)
    with pytest.raises(JournalError, match="maintenance_aws_unavailable"):
        aws(["s3", "cp"])


def test_remote_corruption_prevents_old_local_deletion(tmp_path: Path) -> None:
    journal = captured(tmp_path)
    backup_latest(tmp_path, BUCKET, runner=Remote(tmp_path))
    receipt = tmp_path / f"upload-{SEGMENT}.json"
    os.utime(receipt, (event().at.timestamp(), event().at.timestamp()))
    with pytest.raises(JournalError, match="remote_checksum_conflict"):
        prune_verified(
            tmp_path,
            "b" * 32,
            BUCKET,
            at=event().at + timedelta(days=2),
            runner=Remote(tmp_path, corrupt=True),
        )
    assert journal.verify()[0] == 6


def test_cloudwatch_log_rejection_is_a_failure(tmp_path: Path) -> None:
    captured(tmp_path)
    remote = Remote(tmp_path)

    def rejected(args: list[str]) -> str:
        if args[:2] == ["logs", "put-log-events"]:
            return '{"rejectedLogEventsInfo": {"tooOldLogEventEndIndex": 0}}'
        return remote(args)

    with pytest.raises(JournalError, match="maintenance_log_rejected"):
        maintain(tmp_path, BUCKET, "logs", at=event().at, runner=rejected)


def test_cli_honors_shadow_mode_and_reports_verified_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BOT_MODE", "shadow")
    monkeypatch.setattr(
        "scripts.maintain_shadow.maintain",
        lambda *args, **kwargs: {
            "archive_verified": 1,
            "heartbeat_healthy": 1,
            "order_submission_available": False,
        },
    )
    assert main_args(tmp_path) == 0
    assert json.loads(capsys.readouterr().out)["order_submission_available"] is False


def test_remote_source_restore_precedes_source_pruning(repo_root: Path, tmp_path: Path) -> None:
    from susqali.storage.source import SourceJournal

    journal = captured(tmp_path)
    wire = SourceJournal(tmp_path / f"source-{SEGMENT}.sqlite3")
    raw = (repo_root / "tests/fixtures/susq/tournament_market_detail.json").read_text()
    wire.append("susq_rest", raw, event().at, event().market, 1)
    remote = Remote(tmp_path)
    backup_latest(tmp_path, BUCKET, runner=remote)
    receipt = tmp_path / f"upload-{SEGMENT}.json"
    os.utime(receipt, (event().at.timestamp(), event().at.timestamp()))
    assert (
        prune_verified(tmp_path, "b" * 32, BUCKET, at=event().at + timedelta(days=2), runner=remote)
        >= 5
    )
    assert not wire.path.exists() and not journal.path.exists()
    assert (tmp_path / "remote.zip").exists()


def test_legacy_remote_archive_cannot_claim_new_source_verified(
    repo_root: Path, tmp_path: Path
) -> None:
    from susqali.storage.source import SourceJournal

    captured(tmp_path)
    remote = Remote(tmp_path)
    backup_latest(tmp_path, BUCKET, runner=remote)
    wire = SourceJournal(tmp_path / f"source-{SEGMENT}.sqlite3")
    wire.append(
        "susq_rest",
        (repo_root / "tests/fixtures/susq/tournament_market_detail.json").read_text(),
        event().at,
        event().market,
        1,
    )
    with pytest.raises(JournalError, match="remote_source_conflict"):
        backup_latest(tmp_path, BUCKET, runner=remote)
    assert wire.verify()[0] == 1


def with_context(directory: Path, journal: LiveJournal) -> Path:
    from susqali.app.captured_shadow import replay_captured
    from susqali.operations.research_config import load_research_config

    config = load_research_config(Path("config/research.toml"))
    replay = replay_captured(journal.events(), config)
    summary = directory / f"summary-{SEGMENT}.json"
    summary.write_text(
        json.dumps(
            {
                "segment": SEGMENT,
                "previous_segment": None,
                "research_policy": config.public_summary(),
                "research_config_hash": config.config_hash,
                "replay_configuration_sha256": replay.config_hash,
                "blocked_shadow_sha256": replay.digest(),
                "hypothetical_account": True,
                "unrelated_debug_data": "private-sentinel",
            }
        )
    )
    return summary


def test_remote_context_restores_original_policy_and_pruning_requires_it(tmp_path: Path) -> None:
    import zipfile

    journal = captured(tmp_path)
    summary = with_context(tmp_path, journal)
    remote = Remote(tmp_path)
    backup_latest(tmp_path, BUCKET, runner=remote)
    receipt = tmp_path / f"upload-{SEGMENT}.json"
    os.utime(receipt, (event().at.timestamp(), event().at.timestamp()))
    with zipfile.ZipFile(tmp_path / "remote.zip") as z:
        assert "context.json" in z.namelist()
        assert b"private-sentinel" not in z.read("context.json")
    assert (
        prune_verified(tmp_path, "b" * 32, BUCKET, runner=remote, at=event().at + timedelta(days=2))
        == 5
    )
    assert not summary.exists()


def test_preexisting_archive_cannot_claim_added_context_and_prune_it(tmp_path: Path) -> None:
    journal = captured(tmp_path)
    remote = Remote(tmp_path)
    backup_latest(tmp_path, BUCKET, runner=remote)
    receipt = tmp_path / f"upload-{SEGMENT}.json"
    os.utime(receipt, (event().at.timestamp(), event().at.timestamp()))
    summary = with_context(tmp_path, journal)
    with pytest.raises(JournalError, match="remote_context_conflict"):
        backup_latest(tmp_path, BUCKET, runner=remote)
    with pytest.raises(JournalError, match="remote_context_conflict"):
        prune_verified(tmp_path, "b" * 32, BUCKET, runner=remote, at=event().at + timedelta(days=2))
    assert summary.exists() and journal.path.exists()


@pytest.mark.parametrize(
    "kind", ["oversized", "nonobject", "wrong_segment", "symlink", "duplicate"]
)
def test_bad_summary_cannot_be_archived_as_policy_context(tmp_path: Path, kind: str) -> None:
    journal = captured(tmp_path)
    summary = with_context(tmp_path, journal)
    if kind == "oversized":
        summary.write_bytes(b"x" * 65537)
    elif kind == "nonobject":
        summary.write_text("[]")
    elif kind == "wrong_segment":
        raw = json.loads(summary.read_bytes())
        raw["segment"] = "b" * 32
        summary.write_text(json.dumps(raw))
    elif kind == "symlink":
        other = tmp_path / "other.json"
        summary.rename(other)
        summary.symlink_to(other)
    elif kind == "duplicate":
        summary.write_text('{"segment":"a","segment":"b"}')
    with pytest.raises((JournalError, ValueError)):
        backup_latest(tmp_path, BUCKET, runner=Remote(tmp_path))
    assert not (tmp_path / f"upload-{SEGMENT}.json").exists()
