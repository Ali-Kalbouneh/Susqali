import json
from pathlib import Path

import pytest

from susqali.app.cli import main


@pytest.mark.parametrize("command", ["check-config", "audit-mappings"])
def test_offline_cli(
    command: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    repo_root: Path,
) -> None:
    monkeypatch.chdir(repo_root)
    monkeypatch.setenv("SUSQ_API_KEY", "test-fixture-secret")
    assert main([command]) == 0
    output = capsys.readouterr().out
    assert "test-fixture-secret" not in output
    result = json.loads(output)
    assert result["config"]["order_submission_available"] is False


def test_cli_refuses_live_and_redacts_errors(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> None:
    monkeypatch.chdir(repo_root)
    monkeypatch.setenv("BOT_MODE", "live")
    assert main(["check-config"]) == 2
    assert json.loads(capsys.readouterr().out)["event"] == "validation_failed"
    monkeypatch.delenv("BOT_MODE")
    assert main(["--config", "missing-test-fixture-secret", "check-config"]) == 2
    assert "test-fixture-secret" not in capsys.readouterr().out


def test_no_order_command_exists() -> None:
    with pytest.raises(SystemExit) as result:
        main(["trade"])
    assert result.value.code == 2


def test_invalid_cli_argument_does_not_echo_input(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["do-not-echo-this-secret"])
    output = capsys.readouterr()
    assert "do-not-echo-this-secret" not in output.out + output.err


def test_replay_cli(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo_root)
    assert main(["replay", "tests/fixtures/replay/foundation-v1.jsonl"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["orders_submitted"] == 0
    assert main(["replay", "missing"]) == 2
    assert json.loads(capsys.readouterr().out)["event"] == "validation_failed"
