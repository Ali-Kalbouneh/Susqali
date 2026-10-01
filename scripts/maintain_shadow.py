"""Private shadow-only backup/restore verification and redacted CloudWatch progress."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from susqali.adapters.streaming import epoch_ms
from susqali.domain.events import SourceStatus
from susqali.domain.values import Venue, utc
from susqali.operations.config import load_config
from susqali.operations.health import check_health
from susqali.simulation.recorded import _unique
from susqali.storage.archive import archive_journal, restore_archive
from susqali.storage.capture_context import capture_context, decode_context
from susqali.storage.live import JournalError, LiveJournal
from susqali.storage.source import SourceJournal

Runner = Callable[[list[str]], str]


def aws(arguments: list[str]) -> str:
    try:
        environment = dict(os.environ)
        for name in (
            "AWS_PROFILE",
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
        ):
            environment.pop(name, None)
        environment.update(AWS_CONFIG_FILE="/dev/null", AWS_SHARED_CREDENTIALS_FILE="/dev/null")
        completed = subprocess.run(
            ["aws", *arguments, "--region", "us-east-2", "--no-cli-pager"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
            env=environment,
        )
        if len(completed.stdout) > 100_000:
            raise JournalError("maintenance_response_oversized")
        return completed.stdout
    except (OSError, subprocess.SubprocessError):
        raise JournalError("maintenance_aws_unavailable") from None


def feed_health(directory: Path, at: datetime) -> dict[str, bool]:
    paths = [p for p in directory.glob("capture-*.sqlite3") if not p.is_symlink()]
    if not paths:
        return {v.value: False for v in Venue}
    path = max(paths, key=lambda p: p.stat().st_mtime_ns)
    latest = {}
    markets = set()
    for event in LiveJournal(path).events():
        markets.add(event.market)
        if event.quote is not None:
            latest[(event.market, event.quote.venue)] = event.quote
        elif event.kind == "disconnect" and event.venue is not None:
            latest.pop((event.market, event.venue), None)
    result = {}
    for venue in Venue:
        quotes = [latest.get((market, venue)) for market in markets]
        result[venue.value] = bool(quotes) and all(
            quote is not None
            and quote.status is SourceStatus.HEALTHY
            and timedelta(0) <= at - quote.event_timestamp <= timedelta(seconds=5)
            and timedelta(0) <= at - quote.received_timestamp <= timedelta(seconds=5)
            for quote in quotes
        )
    return result


def summary_context(directory: Path, segment: str) -> bytes | None:
    summary = directory / f"summary-{segment}.json"
    if not summary.exists():
        return None
    if summary.is_symlink() or summary.stat().st_size > 65536:
        raise JournalError("maintenance_summary_invalid")
    value = json.loads(summary.read_bytes(), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise JournalError("maintenance_summary_invalid")
    if "research_policy" not in value:
        return None  # Legacy recording: never claim a policy-linked remote restore.
    context = capture_context(value)
    if decode_context(context)["segment"] != segment:
        raise JournalError("maintenance_context_segment_conflict")
    return context


def backup_latest(directory: Path, bucket: str, *, runner: Runner = aws) -> str:
    raw = (directory / "health.json").read_bytes()
    if len(raw) > 4096:
        raise JournalError("maintenance_heartbeat_invalid")
    segment = json.loads(raw)["segment"]
    if not isinstance(segment, str) or re.fullmatch("[a-f0-9]{32}", segment) is None:
        raise JournalError("maintenance_segment_invalid")
    source = directory / f"backup-{segment}.sqlite3"
    if not source.is_file() or source.is_symlink():
        raise JournalError("maintenance_backup_missing")
    journal = LiveJournal(source)
    expected = journal.verify()
    archive = directory / f"archive-{segment}.zip"
    if archive.is_symlink():
        raise JournalError("maintenance_archive_invalid")
    evidence = directory / f"source-{segment}.sqlite3"
    context = summary_context(directory, segment)
    if not archive.exists():
        archive_journal(
            source,
            archive,
            source_evidence=evidence if evidence.exists() else None,
            context=context,
        )
    if archive.stat().st_size > 50_000_000:
        raise JournalError("maintenance_archive_oversized")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    key = f"capture/segments/{segment}/{digest}.zip"
    receipt = directory / f"upload-{segment}.json"
    already_uploaded = False
    if receipt.is_file() and not receipt.is_symlink() and receipt.stat().st_size < 4096:
        already_uploaded = json.loads(receipt.read_bytes()) == {
            "schema_version": 1,
            "sha256": digest,
            "key": key,
            "verified": True,
        }
    if not already_uploaded:
        runner(
            [
                "s3",
                "cp",
                str(archive),
                f"s3://{bucket}/{key}",
                "--sse",
                "AES256",
                "--only-show-errors",
            ]
        )
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        downloaded = Path(temporary) / "download.zip"
        runner(["s3", "cp", f"s3://{bucket}/{key}", str(downloaded), "--only-show-errors"])
        if not downloaded.is_file() or downloaded.stat().st_size > 50_000_000:
            raise JournalError("maintenance_download_invalid")
        if hashlib.sha256(downloaded.read_bytes()).hexdigest() != digest:
            raise JournalError("maintenance_remote_checksum_conflict")
        restored = Path(temporary) / "restored"
        if restore_archive(downloaded, restored) != expected:
            raise JournalError("maintenance_remote_chain_conflict")
        if LiveJournal(restored / "journal.sqlite3").events() != journal.events():
            raise JournalError("maintenance_remote_replay_conflict")
        if context is not None:
            remote_context = restored / "context.json"
            if not remote_context.is_file() or remote_context.read_bytes() != context:
                raise JournalError("maintenance_remote_context_conflict")
        if evidence.exists():
            remote_source = restored / "source.sqlite3"
            if (
                evidence.is_symlink()
                or not remote_source.is_file()
                or SourceJournal(remote_source).records() != SourceJournal(evidence).records()
            ):
                raise JournalError("maintenance_remote_source_conflict")
    # Receipt appears only after actual remote download and restore success.
    temporary_receipt = directory / f".upload-{uuid4().hex}.tmp"
    descriptor = os.open(temporary_receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump({"schema_version": 1, "sha256": digest, "key": key, "verified": True}, output)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary_receipt, receipt)
    return segment


def prune_verified(
    directory: Path, current: str, bucket: str, *, at: datetime, runner: Runner = aws
) -> int:
    """Retain at least 24h; never prune unverified, active or original source evidence."""
    removed = 0
    cutoff = utc(at).timestamp() - 86400
    for receipt in directory.glob("upload-*.json"):
        match = re.fullmatch(r"upload-([a-f0-9]{32})\.json", receipt.name)
        if match is None or receipt.is_symlink() or receipt.stat().st_size > 4096:
            continue
        segment = match[1]
        if segment == current or receipt.stat().st_mtime > cutoff:
            continue
        source_evidence = directory / f"source-{segment}.sqlite3"
        allowed_sources = {
            source_evidence.name,
            source_evidence.name + "-wal",
            source_evidence.name + "-shm",
        }
        if any(
            path.name not in allowed_sources or path.is_symlink()
            for path in directory.glob(f"source-{segment}*")
        ):
            continue
        evidence = json.loads(receipt.read_bytes())
        digest = evidence.get("sha256")
        if (
            evidence.get("verified") is not True
            or not isinstance(digest, str)
            or re.fullmatch("[a-f0-9]{64}", digest) is None
            or evidence.get("key") != f"capture/segments/{segment}/{digest}.zip"
        ):
            continue
        archive = directory / f"archive-{segment}.zip"
        if (
            not archive.is_file()
            or archive.is_symlink()
            or archive.stat().st_size > 50_000_000
            or hashlib.sha256(archive.read_bytes()).hexdigest() != digest
        ):
            continue
        context = summary_context(directory, segment)
        # Revalidate remote evidence immediately before removing local recovery files.
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            downloaded = Path(temporary) / "download.zip"
            runner(
                [
                    "s3",
                    "cp",
                    f"s3://{bucket}/{evidence['key']}",
                    str(downloaded),
                    "--only-show-errors",
                ]
            )
            if not downloaded.is_file() or downloaded.stat().st_size > 50_000_000:
                raise JournalError("maintenance_download_invalid")
            if hashlib.sha256(downloaded.read_bytes()).hexdigest() != digest:
                raise JournalError("maintenance_remote_checksum_conflict")
            restored = Path(temporary) / "restored"
            restore_archive(downloaded, restored)
            backup = directory / f"backup-{segment}.sqlite3"
            if not backup.is_file() or backup.is_symlink():
                raise JournalError("maintenance_backup_missing")
            if LiveJournal(restored / "journal.sqlite3").events() != LiveJournal(backup).events():
                raise JournalError("maintenance_remote_replay_conflict")
            if context is not None:
                remote_context = restored / "context.json"
                if not remote_context.is_file() or remote_context.read_bytes() != context:
                    raise JournalError("maintenance_remote_context_conflict")
            if source_evidence.exists():
                remote_source = restored / "source.sqlite3"
                if (
                    not remote_source.is_file()
                    or SourceJournal(remote_source).records()
                    != SourceJournal(source_evidence).records()
                ):
                    raise JournalError("maintenance_remote_source_conflict")
        for name in ((f"summary-{segment}.json",) if context is not None else ()) + (
            f"source-{segment}.sqlite3",
            f"source-{segment}.sqlite3-wal",
            f"source-{segment}.sqlite3-shm",
            f"capture-{segment}.sqlite3",
            f"backup-{segment}.sqlite3",
            f"capture-{segment}.jsonl",
            f"archive-{segment}.zip",
        ):
            path = directory / name
            if path.is_file() and not path.is_symlink():
                path.unlink()
                removed += 1
        if removed >= 20:
            break
    return removed


def maintain(
    directory: Path, bucket: str, log_group: str, *, at: datetime, runner: Runner = aws
) -> dict[str, object]:
    if (
        re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) is None
        or re.fullmatch(r"[A-Za-z0-9/_#.-]{1,512}", log_group) is None
        or directory.is_symlink()
    ):
        raise JournalError("maintenance_policy_invalid")
    at = utc(at)
    healthy = check_health(directory, at=at)["healthy"] is True
    report: dict[str, object] = {
        "event": "shadow_maintenance",
        "heartbeat_healthy": int(healthy),
        "archive_verified": 0,
        "feeds_healthy": 0,
        "disk_free_bytes": shutil.disk_usage(directory).free,
        "shadow_ready": False,
        "order_submission_available": False,
    }
    try:
        feeds = feed_health(directory, at)
        report["feeds_healthy"] = int(all(feeds.values()))
        report["feeds"] = feeds
        if healthy:
            current = backup_latest(directory, bucket, runner=runner)
            report["archive_verified"] = 1
            report["files_pruned"] = prune_verified(
                directory, current, bucket, at=at, runner=runner
            )
    except (OSError, ValueError, TypeError, KeyError, JournalError):
        report["archive_verified"] = 0
        report["reason"] = "capture_or_backup_unverified"
    # PutLogEvents remains authoritative if stream creation fails or it already exists.
    with suppress(JournalError):
        runner(
            [
                "logs",
                "create-log-stream",
                "--log-group-name",
                log_group,
                "--log-stream-name",
                "shadow-maintenance",
            ]
        )
    response = runner(
        [
            "logs",
            "put-log-events",
            "--log-group-name",
            log_group,
            "--log-stream-name",
            "shadow-maintenance",
            "--log-events",
            json.dumps(
                [{"timestamp": epoch_ms(at), "message": json.dumps(report, sort_keys=True)}]
            ),
        ]
    )
    if json.loads(response).get("rejectedLogEventsInfo"):
        raise JournalError("maintenance_log_rejected")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--log-group", required=True)
    args = parser.parse_args()
    try:
        if (
            load_config(
                Path("config/defaults.toml"), Path("config/risk.toml"), environ=os.environ
            ).mode.value
            != "shadow"
        ):
            raise JournalError("maintenance_requires_shadow")
        report = maintain(args.directory, args.bucket, args.log_group, at=datetime.now(UTC))
        print(json.dumps(report, sort_keys=True))
        return 0 if report["archive_verified"] == 1 and report["heartbeat_healthy"] == 1 else 2
    except (OSError, ValueError, TypeError, KeyError, JournalError):
        print(json.dumps({"event": "shadow_maintenance_failed", "reason": "unverified_operation"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
