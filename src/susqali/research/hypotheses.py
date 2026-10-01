"""Versioned profit hypotheses with explicit evidence and authority gates."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.values import DomainError, Identifier, utc


class HypothesisError(ValueError):
    """Invalid research record, score, or requested authority transition."""


class HypothesisStatus(StrEnum):
    RESEARCH = "research"
    SHADOW = "shadow"
    CANARY = "canary"
    LIVE_APPROVED = "live_approved"
    REJECTED = "rejected"
    RETIRED = "retired"


class WarningFlag(StrEnum):
    LOOKAHEAD_RISK = "lookahead_risk"
    MULTIPLE_TESTING = "multiple_testing"
    INSUFFICIENT_SAMPLE = "insufficient_sample"


@dataclass(frozen=True, slots=True)
class PromotionEvidence:
    """Declarative evidence supplied by a caller, not an authentication mechanism."""

    out_of_sample_complete: bool = False
    leakage_reviewed: bool = False
    sample_count: int = 0
    macro_checkpoint_id: str | None = None
    macro_reviewed: bool = False
    risk_controls_verified: bool = False
    shadow_interval_passed: bool = False
    canary_reconciled: bool = False
    user_authorized: bool = False


def _decimal(
    value: Decimal, *, minimum: Decimal | None = None, maximum: Decimal | None = None
) -> bool:
    if not isinstance(value, Decimal) or not value.is_finite():
        return False
    parts = value.as_tuple()
    if (
        len(parts.digits) > 36
        or not isinstance(parts.exponent, int)
        or parts.exponent < -18
        or parts.exponent > 18
        or value.adjusted() > 18
    ):
        return False
    return (minimum is None or value >= minimum) and (maximum is None or value <= maximum)


@dataclass(frozen=True, slots=True)
class OpportunityHypothesis:
    hypothesis_id: Identifier
    version: str
    strategy_family: str
    observation: str
    economic_mechanism: str
    falsification_test: str
    required_data: tuple[str, ...]
    expected_edge_per_unit: Decimal
    estimated_fill_probability: Decimal
    estimated_capacity: Decimal
    confidence: Decimal
    execution_risk_penalty: Decimal
    complexity_penalty: Decimal
    correlation_penalty: Decimal
    sample_count: int
    minimum_sample_count: int
    tests_attempted: int
    lookahead_reviewed: bool
    multiple_testing_adjusted: bool
    created_at: datetime
    status: HypothesisStatus = HypothesisStatus.RESEARCH
    rejection_or_retirement_reason: str | None = None
    promotion_evidence: PromotionEvidence | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.hypothesis_id, Identifier):
            raise HypothesisError("Hypothesis identifier must be validated")
        if not self.version or not self.strategy_family:
            raise HypothesisError("Hypothesis version and strategy family are required")
        if not all(
            isinstance(value, str) and value.strip()
            for value in (
                self.observation,
                self.economic_mechanism,
                self.falsification_test,
            )
        ):
            raise HypothesisError("Observation, mechanism, and falsification test are required")
        if (
            type(self.required_data) is not tuple
            or not self.required_data
            or any(not isinstance(item, str) or not item.strip() for item in self.required_data)
        ):
            raise HypothesisError("Required data sources must be specified")
        if not _decimal(self.expected_edge_per_unit):
            raise HypothesisError("Expected edge must be a finite Decimal")
        for value, name in (
            (self.estimated_fill_probability, "fill probability"),
            (self.confidence, "confidence"),
        ):
            if not _decimal(value, minimum=Decimal(0), maximum=Decimal(1)):
                raise HypothesisError(f"{name} must be in [0, 1]")
        for value, name in (
            (self.estimated_capacity, "capacity"),
            (self.execution_risk_penalty, "execution risk penalty"),
            (self.complexity_penalty, "complexity penalty"),
            (self.correlation_penalty, "correlation penalty"),
        ):
            if not _decimal(value, minimum=Decimal(0)):
                raise HypothesisError(f"{name} must be a finite nonnegative Decimal")
        if type(self.sample_count) is not int or self.sample_count < 0:
            raise HypothesisError("Sample count must be a nonnegative integer")
        if type(self.minimum_sample_count) is not int or self.minimum_sample_count <= 0:
            raise HypothesisError("Minimum sample count must be positive")
        if type(self.tests_attempted) is not int or self.tests_attempted <= 0:
            raise HypothesisError("Tests attempted must be a positive integer")
        if (
            type(self.lookahead_reviewed) is not bool
            or type(self.multiple_testing_adjusted) is not bool
        ):
            raise HypothesisError("Leakage and multiple-testing review flags must be booleans")
        if not isinstance(self.status, HypothesisStatus):
            raise HypothesisError("Hypothesis status must be explicit")
        if self.status in (HypothesisStatus.REJECTED, HypothesisStatus.RETIRED):
            if not self.rejection_or_retirement_reason:
                raise HypothesisError("Rejected or retired hypotheses require a reason")
        elif self.rejection_or_retirement_reason is not None:
            raise HypothesisError("Only rejected or retired hypotheses may have a terminal reason")
        if self.promotion_evidence is not None and not isinstance(
            self.promotion_evidence, PromotionEvidence
        ):
            raise HypothesisError("Promotion evidence must use its typed record")
        try:
            object.__setattr__(self, "created_at", utc(self.created_at))
        except DomainError:
            raise HypothesisError("Hypothesis creation time must be timezone-aware") from None

    @property
    def warnings(self) -> tuple[WarningFlag, ...]:
        warnings: list[WarningFlag] = []
        if not self.lookahead_reviewed:
            warnings.append(WarningFlag.LOOKAHEAD_RISK)
        if self.tests_attempted > 1 and not self.multiple_testing_adjusted:
            warnings.append(WarningFlag.MULTIPLE_TESTING)
        if self.sample_count < self.minimum_sample_count:
            warnings.append(WarningFlag.INSUFFICIENT_SAMPLE)
        return tuple(warnings)

    @property
    @decimal_calculation
    def research_score(self) -> Decimal:
        """Transparent queue priority; not a profitability estimate or approval."""
        gross = (
            self.expected_edge_per_unit
            * self.estimated_fill_probability
            * self.estimated_capacity
            * self.confidence
        )
        penalties = self.execution_risk_penalty + self.complexity_penalty + self.correlation_penalty
        warning_penalty = Decimal("0.25") if self.warnings else Decimal(0)
        return gross - penalties - warning_penalty


@dataclass(frozen=True, slots=True)
class HypothesisRegistry:
    entries: tuple[OpportunityHypothesis, ...] = ()

    def __post_init__(self) -> None:
        if type(self.entries) is not tuple:
            raise HypothesisError("Registry entries must be an immutable tuple")
        if any(not isinstance(entry, OpportunityHypothesis) for entry in self.entries):
            raise HypothesisError("Registry entries must be typed hypotheses")
        if any(entry.status is not HypothesisStatus.RESEARCH for entry in self.entries):
            raise HypothesisError("Non-research status can only be created by registry transitions")
        identities = tuple((item.hypothesis_id, item.version) for item in self.entries)
        if len(set(identities)) != len(identities):
            raise HypothesisError("Hypothesis ID and version pairs must be unique")

    @classmethod
    def _after_validated_transition(
        cls, entries: tuple[OpportunityHypothesis, ...]
    ) -> HypothesisRegistry:
        """Internal constructor; transition() has already validated status changes."""
        registry = object.__new__(cls)
        object.__setattr__(registry, "entries", entries)
        return registry

    def register(self, hypothesis: OpportunityHypothesis) -> HypothesisRegistry:
        if not isinstance(hypothesis, OpportunityHypothesis):
            raise HypothesisError("Only typed hypotheses can be registered")
        if any(
            item.hypothesis_id == hypothesis.hypothesis_id and item.version == hypothesis.version
            for item in self.entries
        ):
            raise HypothesisError("Hypothesis version is already registered")
        if hypothesis.status is not HypothesisStatus.RESEARCH:
            raise HypothesisError("New hypotheses must enter in research status")
        return self._after_validated_transition((*self.entries, hypothesis))

    def transition(
        self,
        hypothesis_id: Identifier,
        version: str,
        target: HypothesisStatus,
        *,
        evidence: PromotionEvidence | None = None,
        reason: str | None = None,
    ) -> HypothesisRegistry:
        """Return updated registry after evidence and authority checks."""
        if not isinstance(hypothesis_id, Identifier) or not isinstance(target, HypothesisStatus):
            raise HypothesisError("Transition identity and target status must be typed")
        matches = [
            i
            for i, entry in enumerate(self.entries)
            if entry.hypothesis_id == hypothesis_id and entry.version == version
        ]
        if not matches:
            raise HypothesisError("Hypothesis version is not registered")
        index = matches[0]
        current = self.entries[index]
        if current.status in (HypothesisStatus.REJECTED, HypothesisStatus.RETIRED):
            raise HypothesisError("Terminal hypotheses cannot be changed")
        if target in (HypothesisStatus.REJECTED, HypothesisStatus.RETIRED):
            if not reason or not reason.strip():
                raise HypothesisError("Rejected or retired hypotheses require a reason")
            updated = replace(current, status=target, rejection_or_retirement_reason=reason)
        else:
            self._validate_promotion(current, target, evidence)
            updated = replace(current, status=target, promotion_evidence=evidence)
        entries = list(self.entries)
        entries[index] = updated
        return self._after_validated_transition(tuple(entries))

    @staticmethod
    def _validate_promotion(
        current: OpportunityHypothesis,
        target: HypothesisStatus,
        evidence: PromotionEvidence | None,
    ) -> None:
        if evidence is None or not isinstance(evidence, PromotionEvidence):
            raise HypothesisError("Authority changes require typed promotion evidence")
        if not all(
            type(flag) is bool
            for flag in (
                evidence.out_of_sample_complete,
                evidence.leakage_reviewed,
                evidence.macro_reviewed,
                evidence.risk_controls_verified,
                evidence.shadow_interval_passed,
                evidence.canary_reconciled,
                evidence.user_authorized,
            )
        ):
            raise HypothesisError("Promotion evidence flags must be booleans")
        if type(evidence.sample_count) is not int or evidence.sample_count < 0:
            raise HypothesisError("Promotion sample count must be a nonnegative integer")
        if not evidence.out_of_sample_complete or not evidence.leakage_reviewed:
            raise HypothesisError("Promotion requires out-of-sample and leakage review")
        if evidence.sample_count < current.minimum_sample_count:
            raise HypothesisError("Promotion sample count is below the hypothesis minimum")
        if target is HypothesisStatus.SHADOW:
            if current.status is not HypothesisStatus.RESEARCH:
                raise HypothesisError("Only research hypotheses can enter shadow")
            return
        if not evidence.macro_checkpoint_id or not evidence.macro_reviewed:
            raise HypothesisError("Canary/live promotion requires a reviewed macro checkpoint")
        if not evidence.risk_controls_verified or not evidence.user_authorized:
            raise HypothesisError(
                "Canary/live promotion requires risk verification and user approval"
            )
        if target is HypothesisStatus.CANARY:
            if current.status is not HypothesisStatus.SHADOW or not evidence.shadow_interval_passed:
                raise HypothesisError("Canary requires a passed shadow interval")
            return
        if target is HypothesisStatus.LIVE_APPROVED:
            if current.status is not HypothesisStatus.CANARY or not evidence.canary_reconciled:
                raise HypothesisError("Live approval requires reconciled canary results")
            return
        raise HypothesisError("Unsupported hypothesis authority transition")

    def ranked_research(self) -> tuple[OpportunityHypothesis, ...]:
        """Stable score ordering over nonterminal research ideas only."""
        items = [item for item in self.entries if item.status is HypothesisStatus.RESEARCH]
        return tuple(
            sorted(
                items,
                key=lambda item: (
                    item.research_score.copy_negate(),
                    item.hypothesis_id.value,
                    item.version,
                ),
            )
        )
