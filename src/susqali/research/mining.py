"""Recorded execution evidence -> ranked, falsifiable research-only proposals."""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.values import Identifier
from susqali.research.hypotheses import HypothesisRegistry, HypothesisStatus, OpportunityHypothesis
from susqali.research.replay import ReplayResearchReport


class ResearchMiningError(ValueError):
    """Invalid proposal evidence or research-policy input."""


@dataclass(frozen=True, slots=True)
class ResearchProposal:
    hypothesis: OpportunityHypothesis
    dataset_hash: str
    failure_modes: tuple[str, ...]
    capacity_basis: str
    checkpoint_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MinedResearch:
    registry: HypothesisRegistry
    proposals: tuple[ResearchProposal, ...]
    skipped_terminal_hypotheses: tuple[Identifier, ...]


@decimal_calculation
def mine_execution_hypotheses(
    report: ReplayResearchReport,
    registry: HypothesisRegistry | None = None,
    *,
    minimum_samples: int = 100,
) -> MinedResearch:
    """Prioritize observed reference-value execution; never assert locked arbitrage.

    Expected edge uses the replay's uncalibrated forecast, not a fitted profit
    guarantee. Capacity is observed filled shares over this dataset, not scalable
    daily capacity. Previously rejected/retired mechanisms remain suppressed even
    when a new dataset would produce another version.
    """
    if registry is None:
        registry = HypothesisRegistry()
    if not isinstance(report, ReplayResearchReport) or not isinstance(registry, HypothesisRegistry):
        raise ResearchMiningError("Mining requires typed replay evidence and hypothesis history")
    if type(minimum_samples) is not int or not 2 <= minimum_samples <= 10000:
        raise ResearchMiningError("Minimum sample policy must be within [2, 10000]")
    dataset_hash = report.digest()
    proposals: list[ResearchProposal] = []
    skipped: list[Identifier] = []
    result_registry = registry
    for detector in report.attribution.detectors:
        if detector.filled_shares == 0:
            continue
        identity = json.dumps(
            [
                detector.strategy_id.value,
                detector.detector_name,
                detector.detector_version,
                "reference-value-cost-and-selection-review-v1",
            ],
            separators=(",", ":"),
        )
        hypothesis_id = Identifier("mined:" + hashlib.sha256(identity.encode()).hexdigest())
        history = [entry for entry in registry.entries if entry.hypothesis_id == hypothesis_id]
        if any(
            entry.status in (HypothesisStatus.REJECTED, HypothesisStatus.RETIRED)
            for entry in history
        ):
            skipped.append(hypothesis_id)
            continue
        version = hashlib.sha256(
            json.dumps(
                {
                    "dataset_hash": dataset_hash,
                    "minimum_samples": minimum_samples,
                    "mining_policy": "reference-value-cost-and-selection-review-v1",
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        if any(entry.version == version for entry in history):
            continue
        created_at = report.replay.snapshots[-1][1].captured_at
        hypothesis = OpportunityHypothesis(
            hypothesis_id=hypothesis_id,
            version=version,
            strategy_family="relative_value",
            observation=(
                f"Recorded {detector.filled_shares}/{detector.requested_shares} filled "
                f"shares for {detector.detector_name}/{detector.detector_version}"
            ),
            economic_mechanism=(
                "Reference-value discrepancies may persist long enough to "
                "capture executable value after costs; no external hedge is assumed"
            ),
            falsification_test=(
                "Replay a frozen policy on later held-out markets; reject if "
                "net cost-adjusted edge disappears, executable markouts are adverse, "
                "or scenario/drawdown limits fail"
            ),
            required_data=(
                "versioned three-venue public books",
                "simulated/verified fill ledger",
                "explicit fees",
                "timed executable markouts",
                "held-out outcomes and mapping rules",
            ),
            expected_edge_per_unit=detector.mean_expected_edge_per_share.quantize(Decimal("1e-18")),
            estimated_fill_probability=detector.fill_rate.quantize(Decimal("1e-18")),
            estimated_capacity=Decimal(detector.filled_shares),
            confidence=(
                min(Decimal(1), Decimal(detector.observations) / minimum_samples) / 4
            ).quantize(Decimal("1e-18")),
            execution_risk_penalty=Decimal("0.02"),
            complexity_penalty=Decimal("0.01"),
            correlation_penalty=Decimal("0.02"),
            sample_count=detector.observations,
            minimum_sample_count=minimum_samples,
            tests_attempted=max(1, len(report.attribution.detectors)),
            lookahead_reviewed=False,
            multiple_testing_adjusted=False,
            created_at=created_at,
        )
        proposal = ResearchProposal(
            hypothesis,
            dataset_hash,
            (
                "uncalibrated forecast",
                "fill-selection and stale-book bias",
                "shared national outcome factors",
                "fees/slippage beyond the synthetic model",
                "missing horizon evidence",
                "settlement or mapping mismatch",
            ),
            "Observed filled shares over this recording only; no scaling or daily-capacity claim",
            (
                "MICRO-LEARN-02",
                "MICRO-LEARN-04",
                "MACRO-LEARN-01 personal review",
                "MACRO-SHADOW-01",
                "explicit canary approval",
            ),
        )
        result_registry = result_registry.register(hypothesis)
        proposals.append(proposal)
    ranking = {
        (item.hypothesis_id, item.version): index
        for index, item in enumerate(result_registry.ranked_research())
    }
    proposals.sort(
        key=lambda item: ranking[(item.hypothesis.hypothesis_id, item.hypothesis.version)]
    )
    return MinedResearch(
        result_registry, tuple(proposals), tuple(sorted(skipped, key=lambda item: item.value))
    )
