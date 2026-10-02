import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from susqali.app.competition_capture import CompetitionSourceCapture
from susqali.storage.live import JournalError
from susqali.storage.source import SourceJournal

AT = datetime(2026, 10, 2, tzinfo=UTC)
RAW = json.dumps(
    {
        "event": "broadcast",
        "payload": {"event": "book_dirty", "payload": {"user": "private-do-not-store"}},
    }
)


def capture(path: Path) -> CompetitionSourceCapture:
    return CompetitionSourceCapture(
        path,
        code_revision="a" * 40,
        registry_hash="b" * 64,
        tournament_id="00000000-0000-0000-0000-000000000001",
    )


def test_rotation_retains_every_scoped_input_and_pins_provenance(tmp_path: Path) -> None:
    subject = capture(tmp_path)
    for i in range(1001):
        subject.append("susq_control", RAW, AT, "318", i // 500 + 1)
    summary = subject.finish()
    assert summary["source_records"] == 1001 and summary["source_segments"] == 2
    journals = tuple(tmp_path.glob("*.sqlite3"))
    assert sum(SourceJournal(p).verify()[0] for p in journals) == 1001
    for path in journals:
        provenance = json.loads(path.with_suffix(".provenance.json").read_text())
        complete = json.loads(path.with_suffix(".complete.json").read_text())
        assert provenance["code_revision"] == "a" * 40
        assert (
            not provenance["server_history_complete"]
            and not provenance["order_submission_available"]
        )
        assert complete["source_records"] == SourceJournal(path).verify()[0]
        assert path.stat().st_mode & 0o777 == 0o600
        assert "private-do-not-store" not in str(SourceJournal(path).records())
    assert subject.finish() == summary
    with pytest.raises(JournalError, match="closed"):
        subject.append("susq_control", RAW, AT, "318", 4)


def test_crash_prefix_survives_without_segment_completion(tmp_path: Path) -> None:
    subject = capture(tmp_path)
    subject.append("susq_control", RAW, AT, "318", 1)
    path = next(tmp_path.glob("*.sqlite3"))
    assert path.with_suffix(".provenance.json").is_file()
    assert not path.with_suffix(".complete.json").exists()
    assert SourceJournal(path).verify()[0] == 1
    replacement = capture(tmp_path)
    replacement.append("susq_control", RAW, AT, "319", 1)
    replacement.finish()
    assert len(tuple(tmp_path.glob("*.sqlite3"))) == 2
    assert SourceJournal(path).verify()[0] == 1


def test_disk_pressure_fails_before_accepting_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = capture(tmp_path)
    monkeypatch.setattr(
        "susqali.app.competition_capture.shutil.disk_usage", lambda p: SimpleNamespace(free=0)
    )
    with pytest.raises(JournalError, match="disk_reserve"):
        subject.append("susq_control", RAW, AT, "318", 1)
    assert subject.finish()["source_records"] == 0


@pytest.mark.parametrize(
    "field,value", [("code_revision", "bad"), ("registry_hash", "bad"), ("tournament_id", "bad")]
)
def test_invalid_provenance_is_rejected(tmp_path: Path, field: str, value: str) -> None:
    fields = dict(
        code_revision="a" * 40,
        registry_hash="b" * 64,
        tournament_id="00000000-0000-0000-0000-000000000001",
    )
    fields[field] = value
    with pytest.raises(JournalError, match="policy_invalid"):
        CompetitionSourceCapture(tmp_path, **fields)


def test_metadata_write_error_is_fixed_and_never_claims_input_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = capture(tmp_path)
    monkeypatch.setattr(
        "susqali.app.competition_capture.os.open",
        lambda *a: (_ for _ in ()).throw(OSError("private-error")),
    )
    with pytest.raises(JournalError, match="metadata_failed"):
        subject.append("susq_control", RAW, AT, "318", 1)
    assert subject.records == 0
