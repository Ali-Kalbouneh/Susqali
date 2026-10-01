from dataclasses import replace
from datetime import timedelta
from decimal import Context, Decimal, localcontext
from pathlib import Path

import pytest

from susqali.domain.values import Identifier
from susqali.research.challengers import ChallengerError, ResearchModel, compare_models
from susqali.simulation.recorded import RecordedEvent, load_bot_recording
from tests.replay.test_bot_recording import COSTS, policy


def models(events: tuple[RecordedEvent, ...]) -> tuple[ResearchModel, ResearchModel]:
    request = policy()
    champion = ResearchModel(
        Identifier("champion"),
        Identifier("v1"),
        Identifier("reference-value"),
        events[0].at - timedelta(days=1),
        events[0].at - timedelta(hours=1),
        (request,),
    )
    # A more persistent challenger abstains during this very short test recording.
    challenger_request = replace(
        request, timing_policy=replace(request.timing_policy, minimum_persistence_seconds=1)
    )
    challenger = replace(
        champion,
        model_id=Identifier("challenger"),
        version=Identifier("v2"),
        templates=(challenger_request,),
    )
    return champion, challenger


def test_isolated_comparison_preserves_champion_and_has_no_promotion(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    champion, challenger = models(events)
    before = champion.fingerprint()
    result = compare_models(
        events, champion, challenger, starting_balance=Decimal(100000), costs=COSTS
    )
    assert champion.fingerprint() == before
    assert result.champion.final_net_pnl == Decimal("9.92")
    assert result.challenger.final_net_pnl == 0
    assert result.net_pnl_difference == Decimal("-9.92")
    assert result.champion.unavailable_equity_marks == 3
    assert result.drawdown_difference is None
    assert result.decision_differences > 0
    assert result.champion.recording_hash == result.challenger.recording_hash
    assert result.champion.orders_submitted == result.challenger.orders_submitted == 0
    assert result.promotion_available is False
    assert len(result.digest()) == 64
    with localcontext(Context(prec=3)):
        assert (
            compare_models(
                events, champion, challenger, starting_balance=Decimal(100000), costs=COSTS
            )
            == result
        )
    open_run = compare_models(
        events[:6], champion, challenger, starting_balance=Decimal(100000), costs=COSTS
    )
    assert open_run.net_pnl_difference is None


def test_model_and_cost_changes_cannot_mutate_shared_risk_policy(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    champion, challenger = models(events)
    template = challenger.templates[0]
    changed = replace(
        template,
        risk_limits=replace(template.risk_limits, maximum_contract_notional=Decimal(999999)),
    )
    with pytest.raises(ChallengerError, match="risk policies"):
        compare_models(
            events,
            champion,
            replace(challenger, templates=(changed,)),
            starting_balance=Decimal(100000),
            costs=COSTS,
        )
    with pytest.raises(ChallengerError, match="distinct"):
        compare_models(events, champion, champion, starting_balance=Decimal(100000), costs=COSTS)
    changed_kill = replace(
        template, portfolio_snapshot=replace(template.portfolio_snapshot, kill_switch_active=True)
    )
    assert replace(challenger, templates=(changed_kill,)).fingerprint() != challenger.fingerprint()


def test_boundary_fit_and_future_frozen_artifacts_are_rejected(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    champion, challenger = models(events)
    with pytest.raises(ChallengerError, match="before evaluation"):
        compare_models(
            events,
            champion,
            replace(challenger, frozen_at=events[0].at),
            starting_balance=Decimal(100000),
            costs=COSTS,
        )
    with pytest.raises(ChallengerError, match="training"):
        replace(champion, training_end=champion.frozen_at + timedelta(seconds=1))
    with pytest.raises(ChallengerError, match="recording"):
        compare_models((), champion, challenger, starting_balance=Decimal(100000), costs=COSTS)


@pytest.mark.parametrize(
    "field,value", [("model_id", "bad"), ("version", "bad"), ("templates", ()), ("templates", [])]
)
def test_invalid_model_artifact(field: str, value: object, repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    champion, _ = models(events)
    with pytest.raises(ChallengerError):
        replace(champion, **{field: value})  # type: ignore[arg-type]
    with pytest.raises(ChallengerError, match="unique"):
        replace(champion, templates=(*champion.templates, *champion.templates))


def test_challenger_cannot_reduce_shared_cost_reservation(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    champion, challenger = models(events)
    template = challenger.templates[0]
    cheaper = replace(
        template, edge_config=replace(template.edge_config, per_contract_cost=Decimal("0.004"))
    )
    with pytest.raises(ChallengerError, match="risk policies"):
        compare_models(
            events,
            champion,
            replace(challenger, templates=(cheaper,)),
            starting_balance=Decimal(100000),
            costs=COSTS,
        )
