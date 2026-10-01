import json
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from susqali.app.cli import main
from susqali.operations.health import check_health, write_health
from susqali.operations.secrets import load_aws_api_credential
from susqali.storage.live import JournalError
from tests.integration.test_financial_pipeline import NOW


def test_atomic_health_clock_disk_and_schema_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not check_health(tmp_path, at=NOW)["healthy"]
    write_health(tmp_path, at=NOW, events=10, segment="test")
    assert check_health(tmp_path, at=NOW)["healthy"]
    assert not check_health(tmp_path, at=NOW + timedelta(seconds=181))["healthy"]
    assert not check_health(tmp_path, at=NOW - timedelta(seconds=1))["healthy"]
    assert not check_health(tmp_path, at=NOW, minimum_free_bytes=2**63)["healthy"]
    monkeypatch.setattr("susqali.app.cli.utc_now", lambda: NOW)
    assert main(["check-health", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["healthy"]
    (tmp_path / "health.json").write_bytes(b"invalid")
    assert main(["check-health", str(tmp_path)]) == 2
    capsys.readouterr()
    for payload in (b"x" * 4097, b"{}", b"[]", b'{"schema_version":true}'):
        (tmp_path / "health.json").write_bytes(payload)
        assert not check_health(tmp_path, at=NOW)["healthy"]
    with pytest.raises(JournalError):
        write_health(tmp_path / "missing", at=NOW, events=1, segment="test")


def test_instance_role_secret_reads_do_not_require_human_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        assert "--profile" not in argv
        return subprocess.CompletedProcess(
            argv, 0, b'{"SecretString":"{\\"value\\":\\"test\\"}"}', b""
        )

    monkeypatch.setattr(subprocess, "run", run)
    assert (
        load_aws_api_credential(
            secret_name="test", field_name="value", profile=None, region="us-east-2"
        ).value
        == "test"
    )
