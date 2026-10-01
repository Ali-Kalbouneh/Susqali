import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta
from decimal import Context, Decimal, localcontext
from pathlib import Path

import pytest

from susqali.domain.values import Identifier, Venue
from susqali.research.artifacts import ResearchArtifactError, ResearchArtifactStore
from susqali.research.challengers import ChallengerError
from susqali.research.hypotheses import HypothesisStatus, WarningFlag
from susqali.research.mining import ResearchMiningError, mine_execution_hypotheses
from susqali.research.replay import ReplayResearchReport, replay_research, research_lead_lag
from susqali.simulation.recorded import load_bot_recording
from tests.replay.test_bot_recording import COSTS
from tests.unit.test_challengers import models


def research_report(repo_root: Path) -> ReplayResearchReport:
    path = repo_root / "tests/fixtures/replay/bot-v1.jsonl"
    events, _ = load_bot_recording(path)
    model, _ = models(events)
    return replay_research(path, model, starting_balance=Decimal(100000), costs=COSTS)


def test_recorded_decisions_attribution_versioned_data_and_baseline(
    repo_root: Path, tmp_path: Path
) -> None:
    report = research_report(repo_root)
    baseline = json.loads((repo_root / "tests/baselines/research-v1.json").read_text())
    assert report.source_file_hash == baseline["source_file_hash"]
    assert report.digest() == baseline["research_digest"]
    assert report.attribution.observations == baseline["observations"]
    assert report.attribution.detectors[0].filled_shares == baseline["filled_shares"]
    assert str(report.attribution.expected_net_pnl) == baseline["expected_net_pnl"]
    assert str(report.attribution.settled_net_pnl) == baseline["settled_net_pnl"]
    assert report.attribution.settled_net_pnl == report.replay.final_net_pnl
    assert len(report.price_samples) == baseline["usable_price_samples"]
    assert all(sample.sample_id != Identifier("s:gap") for sample in report.price_samples)
    assert (
        sum(mark.reason != "measured" for _, marks in report.markouts for mark in marks)
        == baseline["unavailable_markouts"]
    )
    assert all(
        decision.financial_decision is not None
        for decision in report.replay.decisions
        if decision.fill is not None
    )
    store = ResearchArtifactStore(tmp_path / "artifacts")
    digest = store.append(report)
    assert digest == report.digest() == store.append(report)
    restored = ResearchArtifactStore(tmp_path / "artifacts").read(digest)
    assert restored["authority"] == "research" and restored["promotion_available"] is False
    assert "snapshots" not in restored and "observations" not in restored
    model_parameters = json.loads(report.model.artifact_json())["parameters"]
    assert all(
        "risk_snapshot" not in template
        and "state" not in template
        and "portfolio_snapshot" not in template
        for template in model_parameters
    )
    changed_measurement = replace(
        report, measurement_policy=replace(report.measurement_policy, maximum_delay_ms=1001)
    )
    assert changed_measurement.digest() != report.digest()
    assert restored["measurement_policy"] == {
        "horizons_ms": [1000, 5000, 30000, 300000, 3600000],
        "maximum_age_ms": 5000,
        "maximum_delay_ms": 1000,
    }
    with localcontext(Context(prec=3)):
        assert research_report(repo_root) == report
    script = """
from pathlib import Path
from tests.integration.test_recorded_research import research_report
from susqali.research.artifacts import ResearchArtifactStore
import sys
report = research_report(Path.cwd())
store = ResearchArtifactStore(Path(sys.argv[1]))
identity = store.append(report)
assert store.read(identity)['promotion_available'] is False
print(identity)
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "artifacts")],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert process.stdout.strip() == digest


def test_mining_falsifiable_proposals_retains_rejections_and_never_promotes(
    repo_root: Path,
) -> None:
    report = research_report(repo_root)
    mined = mine_execution_hypotheses(report)
    assert len(mined.proposals) == 1
    proposal = mined.proposals[0]
    assert proposal.hypothesis.status is HypothesisStatus.RESEARCH
    assert proposal.hypothesis.estimated_capacity == 20
    assert WarningFlag.INSUFFICIENT_SAMPLE in proposal.hypothesis.warnings
    assert WarningFlag.LOOKAHEAD_RISK in proposal.hypothesis.warnings
    assert proposal.failure_modes and proposal.hypothesis.falsification_test
    assert proposal.hypothesis.created_at >= max(
        item.settled_at for item in report.observations if item.settled_at is not None
    )
    assert mine_execution_hypotheses(report, mined.registry).proposals == ()
    rejected = mined.registry.transition(
        proposal.hypothesis.hypothesis_id,
        proposal.hypothesis.version,
        HypothesisStatus.REJECTED,
        reason="Synthetic-only evidence is not a valid profitability test",
    )
    retained = mine_execution_hypotheses(report, rejected)
    assert retained.proposals == ()
    assert retained.skipped_terminal_hypotheses == (proposal.hypothesis.hypothesis_id,)
    assert retained.registry.entries[0].rejection_or_retirement_reason is not None
    with localcontext(Context(prec=3)):
        assert mine_execution_hypotheses(report) == mined
    with pytest.raises(ResearchMiningError):
        mine_execution_hypotheses(report, minimum_samples=True)


def test_artifact_corruption_and_interrupted_publish_fail_closed(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = research_report(repo_root)
    store = ResearchArtifactStore(tmp_path / "artifacts")
    with monkeypatch.context() as patch:

        def fail_link(source: object, target: object) -> None:
            raise OSError("injected publish interruption")

        patch.setattr(os, "link", fail_link)
        with pytest.raises(ResearchArtifactError, match="publish"):
            store.append(report)
    assert tuple(store.directory.iterdir()) == ()
    digest = store.append(report)
    path = store.directory / f"{digest}.json"
    path.write_text("corrupted")
    with pytest.raises(ResearchArtifactError, match="checksum"):
        store.read(digest)
    with pytest.raises(ResearchArtifactError, match="conflicts"):
        store.append(report)


@pytest.mark.parametrize(
    "payload",
    [
        "{}",
        "[]",
        "not-json",
        '{"schema_version":true,"authority":"research","promotion_available":false}',
        '{"schema_version":1,"authority":"live","promotion_available":true}',
    ],
)
def test_invalid_artifact_schema_is_not_accepted(tmp_path: Path, payload: str) -> None:
    digest = hashlib.sha256(payload.encode()).hexdigest()
    (tmp_path / f"{digest}.json").write_text(payload)
    with pytest.raises(ResearchArtifactError):
        ResearchArtifactStore(tmp_path).read(digest)


def test_artifact_identity_symlinks_and_absent_data(tmp_path: Path, repo_root: Path) -> None:
    store = ResearchArtifactStore(tmp_path)
    with pytest.raises(ResearchArtifactError):
        store.read("../secret")
    with pytest.raises(ResearchArtifactError):
        store.read("a" * 64)
    report = research_report(repo_root)
    target = tmp_path / f"{report.digest()}.json"
    target.symlink_to(tmp_path / "missing.json")
    with pytest.raises(ResearchArtifactError, match="symbolic"):
        store.append(report)
    with pytest.raises(ResearchArtifactError, match="symbolic"):
        store.read(report.digest())


def test_no_trade_or_unsettled_reports_do_not_invent_outcomes(
    repo_root: Path, tmp_path: Path
) -> None:
    path = repo_root / "tests/fixtures/replay/bot-v1.jsonl"
    events, _ = load_bot_recording(path)
    champion, challenger = models(events)
    empty = replay_research(path, challenger, starting_balance=Decimal(100000), costs=COSTS)
    assert empty.attribution.observations == 0
    assert mine_execution_hypotheses(empty).proposals == ()
    lines = path.read_text().splitlines()
    prefix = tmp_path / "prefix.jsonl"
    prefix.write_text("\n".join(lines[:6]))
    open_report = replay_research(prefix, champion, starting_balance=Decimal(100000), costs=COSTS)
    assert open_report.replay.final_net_pnl is None
    assert open_report.attribution.unsettled_observations == 1
    assert open_report.attribution.settled_net_pnl == 0
    with pytest.raises(ChallengerError, match="frozen"):
        replay_research(
            path,
            replace(champion, frozen_at=events[0].at),
            starting_balance=Decimal(100000),
            costs=COSTS,
        )
    with pytest.raises(ValueError, match="horizons"):
        replay_research(
            path, challenger, starting_balance=Decimal(100000), costs=COSTS, horizons_ms=()
        )


def test_recorded_markout_evidence_and_version_bound_leadlag(
    repo_root: Path, tmp_path: Path
) -> None:
    path = repo_root / "tests/fixtures/replay/bot-v1.jsonl"
    events, _ = load_bot_recording(path)
    champion, _ = models(events)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    quote_row = json.loads(json.dumps(rows[2]))
    at = events[0].at + timedelta(seconds=2.3)
    quote_row.update(event_id="s:mark", kind="snapshot", at=at.isoformat())
    quote_row["quote"].update(
        bid_ticks=550000,
        ask_ticks=600000,
        sequence=5,
        received_timestamp=at.isoformat(),
        event_timestamp=at.isoformat(),
    )
    settle = rows[-2]
    settle["at"] = (events[0].at + timedelta(seconds=7)).isoformat()
    end = rows[-1]
    end["at"] = (events[0].at + timedelta(seconds=7.1)).isoformat()
    recording = tmp_path / "markout.jsonl"
    recording.write_text(
        "\n".join(json.dumps(row, sort_keys=True) for row in [*rows[:-2], quote_row, settle, end])
    )
    report = replay_research(
        recording, champion, starting_balance=Decimal(100000), costs=COSTS, horizons_ms=(1000,)
    )
    assert all(marks[0].reason == "measured" for _, marks in report.markouts)
    assert all(marks[0].entry_fee_adjusted_pnl == Decimal("0.47") for _, marks in report.markouts)
    study = research_lead_lag(
        report,
        source=Venue.KALSHI,
        target=Venue.SUSQ,
        interval_ms=1000,
        lag_ms=1000,
        split_at=at,
        evaluation_end=at + timedelta(seconds=100),
    )
    assert study.dataset_hash == report.digest()
    assert "insufficient_sample" in study.time_split.evaluation.warnings
    assert study.time_split.promotion_available is False


def test_directory_flush_failure_is_recoverable_after_atomic_publish(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = research_report(repo_root)
    store = ResearchArtifactStore(tmp_path)
    original = os.fsync
    calls = 0

    def fail_directory(descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected directory flush failure")
        original(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_directory)
        with pytest.raises(ResearchArtifactError, match="publish"):
            store.append(report)
    assert (tmp_path / f"{report.digest()}.json").exists()
    assert store.append(report) == report.digest()
    assert store.read(report.digest())["authority"] == "research"
    assert list(tmp_path.glob(".research-*")) == []


def test_artifact_bounded_size_and_invalid_report_types(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = research_report(repo_root)
    with pytest.raises(ResearchArtifactError):
        ResearchArtifactStore("bad")  # type: ignore[arg-type]
    store = ResearchArtifactStore(tmp_path)
    with pytest.raises(ResearchArtifactError):
        store.append(None)  # type: ignore[arg-type]
    with monkeypatch.context() as patch:
        patch.setattr(ReplayResearchReport, "artifact_json", lambda self: " " * 5000001)
        with pytest.raises(ResearchArtifactError, match="bounded"):
            store.append(report)


def test_mining_version_includes_sample_policy(repo_root: Path) -> None:
    report = research_report(repo_root)
    first = mine_execution_hypotheses(report, minimum_samples=100)
    changed = mine_execution_hypotheses(report, first.registry, minimum_samples=200)
    assert len(changed.proposals) == 1
    left, right = first.proposals[0].hypothesis, changed.proposals[0].hypothesis
    assert left.hypothesis_id == right.hypothesis_id
    assert left.version != right.version
    assert left.confidence != right.confidence
    assert mine_execution_hypotheses(report, changed.registry, minimum_samples=200).proposals == ()


def test_delayed_quote_cannot_backdate_markouts_or_temporal_samples(
    repo_root: Path, tmp_path: Path
) -> None:
    original = repo_root / "tests/fixtures/replay/bot-v1.jsonl"
    events, _ = load_bot_recording(original)
    champion, _ = models(events)
    rows = [json.loads(line) for line in original.read_text().splitlines()]
    delayed = json.loads(json.dumps(rows[9]))
    delayed["event_id"] = "delayed:mark"
    delayed["at"] = (events[0].at + timedelta(seconds=4)).isoformat()
    receipt = (events[0].at + timedelta(seconds=2.2)).isoformat()
    delayed["quote"].update(received_timestamp=receipt, event_timestamp=receipt)
    rows[-2]["at"] = (events[0].at + timedelta(seconds=7)).isoformat()
    rows[-1]["at"] = (events[0].at + timedelta(seconds=8)).isoformat()
    path = tmp_path / "delayed.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in (*rows[:-2], delayed, *rows[-2:])))
    report = replay_research(
        path,
        champion,
        starting_balance=Decimal(100000),
        costs=COSTS,
        horizons_ms=(1000,),
        maximum_delay_ms=1000,
    )
    assert all(mark.reason == "evidence_missing" for _, marks in report.markouts for mark in marks)
    sample = next(
        sample for sample in report.price_samples if sample.sample_id == Identifier("delayed:mark")
    )
    assert sample.observed_at == events[0].at + timedelta(seconds=4)


def test_artifact_directory_failure_uses_store_error(repo_root: Path, tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("existing file")
    with pytest.raises(ResearchArtifactError, match="publish"):
        ResearchArtifactStore(blocked).append(research_report(repo_root))
    assert blocked.read_text() == "existing file"
