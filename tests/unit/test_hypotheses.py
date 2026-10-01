from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import pytest

from susqali.domain.values import Identifier
from susqali.research.hypotheses import (
    HypothesisError,
    HypothesisRegistry,
    HypothesisStatus,
    OpportunityHypothesis,
    PromotionEvidence,
    WarningFlag,
)

NOW = datetime(2026, 9, 30, tzinfo=UTC)


def hypothesis(
    name: str = "test-idea",
    *,
    status: HypothesisStatus = HypothesisStatus.RESEARCH,
    reason: str | None = None,
) -> OpportunityHypothesis:
    return OpportunityHypothesis(
        hypothesis_id=Identifier(name),
        version="v1",
        strategy_family="microstructure",
        observation="Repeated dislocation after a public reference move",
        economic_mechanism="A stale resting ask remains briefly available",
        falsification_test="Time-split replay with conservative fill selection",
        required_data=("canonical books", "receipt timestamps", "fills"),
        expected_edge_per_unit=Decimal("0.10"),
        estimated_fill_probability=Decimal("0.5"),
        estimated_capacity=Decimal(10),
        confidence=Decimal("0.8"),
        execution_risk_penalty=Decimal("0.05"),
        complexity_penalty=Decimal("0.01"),
        correlation_penalty=Decimal("0.02"),
        sample_count=50,
        minimum_sample_count=40,
        tests_attempted=1,
        lookahead_reviewed=True,
        multiple_testing_adjusted=True,
        created_at=NOW,
        status=status,
        rejection_or_retirement_reason=reason,
    )


def test_research_score_is_transparent_warned_and_not_an_authority() -> None:
    candidate = hypothesis()
    assert candidate.research_score == Decimal("0.32")
    assert candidate.warnings == ()
    warned = replace(
        candidate,
        sample_count=1,
        lookahead_reviewed=False,
        tests_attempted=5,
        multiple_testing_adjusted=False,
    )
    assert set(warned.warnings) == {
        WarningFlag.LOOKAHEAD_RISK,
        WarningFlag.MULTIPLE_TESTING,
        WarningFlag.INSUFFICIENT_SAMPLE,
    }
    assert warned.research_score == Decimal("0.07")
    assert candidate.status is HypothesisStatus.RESEARCH


def test_registry_registration_is_immutable_unique_and_research_only() -> None:
    base = HypothesisRegistry()
    item = hypothesis()
    registry = base.register(item)
    assert base.entries == ()
    assert registry.entries == (item,)
    with pytest.raises(HypothesisError, match="already registered"):
        registry.register(item)
    with pytest.raises(HypothesisError, match="research status"):
        registry.register(hypothesis("pre-promoted", status=HypothesisStatus.SHADOW))
    with pytest.raises(HypothesisError, match="typed hypotheses"):
        HypothesisRegistry((cast(Any, "bad"),))
    with pytest.raises(HypothesisError, match="typed hypotheses"):
        base.register(cast(Any, "bad"))
    with pytest.raises(HypothesisError, match="Non-research status"):
        HypothesisRegistry((hypothesis("bypass", status=HypothesisStatus.LIVE_APPROVED),))
    with pytest.raises(HypothesisError, match="unique"):
        HypothesisRegistry((item, item))


def test_ranked_research_is_stable_and_excludes_terminal_or_promoted_entries() -> None:
    first = hypothesis("first")
    better = replace(first, hypothesis_id=Identifier("better"), estimated_capacity=Decimal(20))
    tie = replace(first, hypothesis_id=Identifier("tie"))
    retired = hypothesis("old")
    shadow = hypothesis("shadow")
    registry = HypothesisRegistry((first, better, tie, retired, shadow))
    evidence = PromotionEvidence(
        out_of_sample_complete=True,
        leakage_reviewed=True,
        sample_count=50,
    )
    registry = registry.transition(
        retired.hypothesis_id, retired.version, HypothesisStatus.RETIRED, reason="Decayed"
    )
    registry = registry.transition(
        shadow.hypothesis_id, shadow.version, HypothesisStatus.SHADOW, evidence=evidence
    )
    assert tuple(item.hypothesis_id.value for item in registry.ranked_research()) == (
        "better",
        "first",
        "tie",
    )


def test_missing_and_malformed_transition_requests_fail_closed() -> None:
    registry = HypothesisRegistry((hypothesis(),))
    with pytest.raises(HypothesisError, match="not registered"):
        registry.transition(
            Identifier("missing"), "v1", HypothesisStatus.SHADOW, evidence=PromotionEvidence()
        )
    with pytest.raises(HypothesisError, match="typed"):
        registry.transition("test-idea", "v1", HypothesisStatus.SHADOW)  # type: ignore[arg-type]
    with pytest.raises(HypothesisError, match="typed promotion evidence"):
        registry.transition(Identifier("test-idea"), "v1", HypothesisStatus.SHADOW)


def test_reject_and_retire_require_reasons_and_are_terminal() -> None:
    registry = HypothesisRegistry((hypothesis(),))
    with pytest.raises(HypothesisError, match="require a reason"):
        registry.transition(Identifier("test-idea"), "v1", HypothesisStatus.REJECTED)
    rejected = registry.transition(
        Identifier("test-idea"), "v1", HypothesisStatus.REJECTED, reason="No out-of-sample edge"
    )
    assert rejected.entries[0].rejection_or_retirement_reason == "No out-of-sample edge"
    with pytest.raises(HypothesisError, match="Terminal hypotheses"):
        rejected.transition(
            Identifier("test-idea"),
            "v1",
            HypothesisStatus.SHADOW,
            evidence=PromotionEvidence(
                out_of_sample_complete=True,
                leakage_reviewed=True,
                sample_count=50,
            ),
        )
    retired = registry.transition(
        Identifier("test-idea"), "v1", HypothesisStatus.RETIRED, reason="Edge decayed"
    )
    assert retired.entries[0].status is HypothesisStatus.RETIRED


def test_shadow_requires_out_of_sample_leakage_and_minimum_sample_evidence() -> None:
    registry = HypothesisRegistry((hypothesis(),))
    key = Identifier("test-idea")
    for evidence in (
        PromotionEvidence(sample_count=50, leakage_reviewed=True),
        PromotionEvidence(sample_count=50, out_of_sample_complete=True),
        PromotionEvidence(out_of_sample_complete=True, leakage_reviewed=True, sample_count=10),
    ):
        with pytest.raises(HypothesisError):
            registry.transition(key, "v1", HypothesisStatus.SHADOW, evidence=evidence)
    valid = PromotionEvidence(
        out_of_sample_complete=True,
        leakage_reviewed=True,
        sample_count=50,
    )
    promoted = registry.transition(key, "v1", HypothesisStatus.SHADOW, evidence=valid)
    assert promoted.entries[0].status is HypothesisStatus.SHADOW
    assert promoted.entries[0].promotion_evidence == valid
    assert registry.entries[0].status is HypothesisStatus.RESEARCH


def test_canary_and_live_authority_require_macro_review_user_authorization_and_gates() -> None:
    registry = HypothesisRegistry((hypothesis(),))
    key = Identifier("test-idea")
    evidence = PromotionEvidence(
        out_of_sample_complete=True,
        leakage_reviewed=True,
        sample_count=50,
        macro_checkpoint_id="MACRO-ALPHA-01",
        macro_reviewed=True,
        risk_controls_verified=True,
        shadow_interval_passed=True,
        canary_reconciled=True,
        user_authorized=True,
    )
    shadow = registry.transition(
        key,
        "v1",
        HypothesisStatus.SHADOW,
        evidence=replace(evidence, macro_checkpoint_id=None, macro_reviewed=False),
    )
    canary = shadow.transition(key, "v1", HypothesisStatus.CANARY, evidence=evidence)
    assert canary.entries[0].status is HypothesisStatus.CANARY
    live = canary.transition(key, "v1", HypothesisStatus.LIVE_APPROVED, evidence=evidence)
    assert live.entries[0].status is HypothesisStatus.LIVE_APPROVED


@pytest.mark.parametrize(
    "changes",
    [
        {"macro_checkpoint_id": None},
        {"macro_reviewed": False},
        {"risk_controls_verified": False},
        {"user_authorized": False},
        {"shadow_interval_passed": False},
    ],
)
def test_canary_rejects_missing_macro_risk_authorization_or_shadow_gate(
    changes: dict[str, object],
) -> None:
    registry = HypothesisRegistry((hypothesis(),))
    key = Identifier("test-idea")
    research_evidence = PromotionEvidence(
        out_of_sample_complete=True,
        leakage_reviewed=True,
        sample_count=50,
    )
    shadow = registry.transition(key, "v1", HypothesisStatus.SHADOW, evidence=research_evidence)
    invalid_evidence = replace(
        PromotionEvidence(
            out_of_sample_complete=True,
            leakage_reviewed=True,
            sample_count=50,
            macro_checkpoint_id="MACRO-ALPHA-01",
            macro_reviewed=True,
            risk_controls_verified=True,
            shadow_interval_passed=True,
            user_authorized=True,
        ),
        **cast(Any, changes),
    )
    with pytest.raises(HypothesisError):
        shadow.transition(key, "v1", HypothesisStatus.CANARY, evidence=invalid_evidence)


def test_live_requires_current_canary_and_reconciled_results() -> None:
    registry = HypothesisRegistry((hypothesis(),))
    key = Identifier("test-idea")
    evidence = PromotionEvidence(
        out_of_sample_complete=True,
        leakage_reviewed=True,
        sample_count=50,
        macro_checkpoint_id="MACRO-ALPHA-01",
        macro_reviewed=True,
        risk_controls_verified=True,
        shadow_interval_passed=True,
        canary_reconciled=True,
        user_authorized=True,
    )
    with pytest.raises(HypothesisError, match="reconciled canary"):
        registry.transition(key, "v1", HypothesisStatus.LIVE_APPROVED, evidence=evidence)
    shadow = registry.transition(key, "v1", HypothesisStatus.SHADOW, evidence=evidence)
    with pytest.raises(HypothesisError, match="Canary requires"):
        shadow.transition(
            key,
            "v1",
            HypothesisStatus.CANARY,
            evidence=replace(evidence, shadow_interval_passed=False),
        )


def test_shadow_transition_and_unsupported_authority_are_rejected() -> None:
    registry = HypothesisRegistry((hypothesis(),))
    key = Identifier("test-idea")
    evidence = PromotionEvidence(
        out_of_sample_complete=True,
        leakage_reviewed=True,
        sample_count=50,
    )
    shadow = registry.transition(key, "v1", HypothesisStatus.SHADOW, evidence=evidence)
    with pytest.raises(HypothesisError, match="Only research hypotheses"):
        shadow.transition(key, "v1", HypothesisStatus.SHADOW, evidence=evidence)
    with pytest.raises(HypothesisError, match="Unsupported"):
        registry.transition(
            key,
            "v1",
            HypothesisStatus.RESEARCH,
            evidence=PromotionEvidence(
                out_of_sample_complete=True,
                leakage_reviewed=True,
                sample_count=50,
                macro_checkpoint_id="MACRO-ALPHA-01",
                macro_reviewed=True,
                risk_controls_verified=True,
                user_authorized=True,
            ),
        )


def test_promotion_evidence_types_and_counts_are_validated() -> None:
    registry = HypothesisRegistry((hypothesis(),))
    key = Identifier("test-idea")
    bad_bool = PromotionEvidence(
        out_of_sample_complete=True,
        leakage_reviewed=True,
        sample_count=50,
        user_authorized=cast(Any, 1),
    )
    with pytest.raises(HypothesisError, match="flags must be booleans"):
        registry.transition(key, "v1", HypothesisStatus.SHADOW, evidence=bad_bool)
    for count in (-1, True):
        with pytest.raises(HypothesisError, match="sample count"):
            registry.transition(
                key,
                "v1",
                HypothesisStatus.SHADOW,
                evidence=PromotionEvidence(
                    out_of_sample_complete=True,
                    leakage_reviewed=True,
                    sample_count=cast(Any, count),
                ),
            )


@pytest.mark.parametrize(
    "changes",
    [
        {"hypothesis_id": "bad"},
        {"version": ""},
        {"strategy_family": ""},
        {"observation": ""},
        {"economic_mechanism": ""},
        {"falsification_test": ""},
        {"required_data": ()},
        {"required_data": ("",)},
        {"expected_edge_per_unit": Decimal("NaN")},
        {"expected_edge_per_unit": Decimal("1E-19")},
        {"estimated_fill_probability": Decimal("1.1")},
        {"estimated_capacity": Decimal(-1)},
        {"confidence": Decimal(-1)},
        {"execution_risk_penalty": Decimal(-1)},
        {"complexity_penalty": Decimal("NaN")},
        {"correlation_penalty": Decimal(-1)},
        {"sample_count": -1},
        {"minimum_sample_count": 0},
        {"tests_attempted": 0},
        {"lookahead_reviewed": 1},
        {"multiple_testing_adjusted": 0},
        {"status": "live"},
        {"status": HypothesisStatus.REJECTED},
        {"rejection_or_retirement_reason": "spurious"},
        {"promotion_evidence": "bad"},
        {"created_at": datetime(2026, 9, 30)},
    ],
)
def test_hypothesis_contract_rejects_malformed_fields(changes: dict[str, object]) -> None:
    with pytest.raises((HypothesisError, ValueError)):
        replace(hypothesis(), **cast(Any, changes))


@pytest.mark.parametrize(
    "target", [HypothesisStatus.REJECTED, HypothesisStatus.RETIRED, HypothesisStatus.SHADOW]
)
def test_register_after_transition_preserves_existing_status(target: HypothesisStatus) -> None:
    first = hypothesis()
    registry = HypothesisRegistry((first,)).transition(
        first.hypothesis_id,
        first.version,
        target,
        reason="No edge" if target is not HypothesisStatus.SHADOW else None,
        evidence=PromotionEvidence(
            out_of_sample_complete=True, leakage_reviewed=True, sample_count=50
        ),
    )
    updated = registry.register(hypothesis("new"))
    assert updated.entries[0] == registry.entries[0]
    assert updated.entries[1].status is HypothesisStatus.RESEARCH
    assert len(registry.entries) == 1


@pytest.mark.parametrize("container", [list, iter])
def test_registry_rejects_mutable_and_single_use_containers(container: Any) -> None:
    with pytest.raises(HypothesisError, match="immutable tuple"):
        HypothesisRegistry(container((hypothesis(),)))


def test_research_score_and_ranking_ignore_ambient_decimal_context() -> None:
    from decimal import Inexact, localcontext

    first = hypothesis("a")
    better = replace(first, hypothesis_id=Identifier("z"), expected_edge_per_unit=Decimal("0.101"))
    registry = HypothesisRegistry((first, better))
    expected = registry.ranked_research()
    score = better.research_score
    with localcontext() as context:
        context.prec = 1
        context.Emax = 1
        context.Emin = -1
        context.traps[Inexact] = True
        assert better.research_score == score
        assert registry.ranked_research() == expected
