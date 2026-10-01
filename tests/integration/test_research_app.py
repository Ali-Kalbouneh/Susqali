import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from susqali.app.cli import main
from susqali.app.research import run_recorded_research
from susqali.operations.config import AppConfig, ConfigurationError, Mode
from susqali.operations.research_config import load_research_config
from susqali.research.artifacts import ResearchArtifactStore
from susqali.simulation.recorded import load_bot_recording
from tests.unit.test_challengers import models


def test_configured_application_replay_matches_research_baseline(repo_root: Path) -> None:
    path = repo_root / "tests/fixtures/replay/bot-v1.jsonl"
    events, _ = load_bot_recording(path)
    model, _ = models(events)
    config = load_research_config(repo_root / "config/research.toml")
    baseline = json.loads((repo_root / "tests/baselines/research-v1.json").read_text())
    for mode in (Mode.RESEARCH, Mode.BACKTEST, Mode.REPLAY):
        report = run_recorded_research(path, model, AppConfig(mode=mode), config)
        assert report.digest() == baseline["research_digest"]
    for mode in (Mode.SHADOW, Mode.HALTED):
        with pytest.raises(ConfigurationError):
            run_recorded_research(path, model, AppConfig(mode=mode), config)
    with pytest.raises(ConfigurationError):
        run_recorded_research(path, model, AppConfig(), None)  # type: ignore[arg-type]
    assert replace(config, queue_model=config.queue_model) == config


def test_offline_research_cli_and_verified_artifact(
    repo_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(repo_root)
    monkeypatch.setenv("SUSQ_API_KEY", "do-not-echo-secret")
    assert main(["check-research-config"]) == 0
    output = capsys.readouterr().out
    assert "do-not-echo-secret" not in output
    result = json.loads(output)
    assert result["research_config"]["authority"] == "research"
    assert result["config"]["risk"]["maximum_order_notional"] == "0"
    config = load_research_config(repo_root / "config/research.toml")
    assert result["research_config_hash"] == config.config_hash
    path = repo_root / "tests/fixtures/replay/bot-v1.jsonl"
    events, _ = load_bot_recording(path)
    model, _ = models(events)
    report = run_recorded_research(path, model, AppConfig(), config)
    digest = ResearchArtifactStore(tmp_path).append(report)
    command = ["inspect-research", digest, "--directory", str(tmp_path)]
    assert main(command) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["artifact_digest"] == digest
    assert inspected["promotion_available"] is False
    assert inspected["provenance_authenticated"] is False
    (tmp_path / f"{digest}.json").write_text("corrupted")
    assert main(command) == 2
    assert json.loads(capsys.readouterr().out)["event"] == "validation_failed"
    assert main(["check-research-config", "--policy", "do-not-echo-secret"]) == 2
    assert "do-not-echo-secret" not in capsys.readouterr().out
    monkeypatch.setenv("BOT_MODE", "live")
    assert main(["check-research-config"]) == 2
    assert json.loads(capsys.readouterr().out)["event"] == "validation_failed"


def test_inspection_never_echoes_untrusted_artifact_fields(
    repo_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(repo_root)
    payload = json.dumps(
        {
            "schema_version": 1,
            "authority": "research",
            "promotion_available": False,
            "unexpected_secret": "do-not-echo-secret",
        }
    ).encode()
    digest = hashlib.sha256(payload).hexdigest()
    (tmp_path / f"{digest}.json").write_bytes(payload)
    assert main(["inspect-research", digest, "--directory", str(tmp_path)]) == 0
    assert "do-not-echo-secret" not in capsys.readouterr().out
    assert main(["inspect-research", "do-not-echo-secret", "--directory", str(tmp_path)]) == 2
    assert "do-not-echo-secret" not in capsys.readouterr().out
