import json
import time
from pathlib import Path

import pytest

from susqali.app import cli
from susqali.operations.secrets import ApiCredential
from tests.integration.test_leaderboard_monitor import NOW, Reader
from tests.unit.test_leaderboard import board


def test_bounded_cli_monitor_emits_readings_and_cannot_change_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "load_aws_api_credential", lambda **kwargs: ApiCredential("synthetic"))
    reader = Reader([board(), board()])
    monkeypatch.setattr(cli, "TournamentReadTransport", lambda credential: reader)
    monkeypatch.setattr(cli, "utc_now", lambda: NOW)
    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    assert (
        cli.main(
            ["monitor-leaderboard", "--samples", "2", "--directory", str(tmp_path / "private")]
        )
        == 0
    )
    outputs = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(outputs) == 2 and waits == [300]
    for report in outputs:
        assert report["event"] == "leaderboard_observed"
        assert report["config"]["risk"]["maximum_order_notional"] == "0"
        assert report["risk_sizing_enabled"] is False
        assert report["order_submission_available"] is False


@pytest.mark.parametrize("samples", ["0", "13"])
def test_cli_invalid_monitor_duration_is_redacted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], samples: str
) -> None:
    monkeypatch.setattr(cli, "load_aws_api_credential", lambda **kwargs: ApiCredential("synthetic"))
    assert cli.main(["monitor-leaderboard", "--samples", samples]) == 2
    assert json.loads(capsys.readouterr().out)["event"] == "validation_failed"
