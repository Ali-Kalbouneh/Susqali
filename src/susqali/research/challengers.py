"""Immutable, offline champion/challenger replay; no promotion or live authority."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.values import Identifier, utc
from susqali.finance.decision import FinancialDecisionRequest
from susqali.simulation.bot import ExecutionCostModel
from susqali.simulation.fills import QueueModel
from susqali.simulation.recorded import RecordedEvent
from susqali.simulation.runner import (
    BotReplayResult,
    _configuration_hash,
    _json,
    replay_policy_parameters,
    run_bot_recording,
)


class ChallengerError(ValueError):
    """Invalid frozen model artifact or an unsafe comparison boundary."""


@dataclass(frozen=True, slots=True)
class ResearchModel:
    model_id: Identifier
    version: Identifier
    hypothesis_id: Identifier
    training_end: datetime
    frozen_at: datetime
    templates: tuple[FinancialDecisionRequest, ...]

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, Identifier)
            for value in (self.model_id, self.version, self.hypothesis_id)
        ):
            raise ChallengerError("Models require canonical versioned hypothesis identity")
        object.__setattr__(self, "training_end", utc(self.training_end))
        object.__setattr__(self, "frozen_at", utc(self.frozen_at))
        if self.training_end > self.frozen_at:
            raise ChallengerError("A model cannot be frozen before its training completes")
        if (
            type(self.templates) is not tuple
            or not self.templates
            or any(not isinstance(item, FinancialDecisionRequest) for item in self.templates)
        ):
            raise ChallengerError("Model policy templates must be immutable validated inputs")
        if len({item.market for item in self.templates}) != len(self.templates):
            raise ChallengerError("Model policies must have unique markets")

    def artifact_json(self) -> str:
        # Reuse the replay engine's exact immutable-policy identity; dynamic
        # starting quotes/accounts are not fitted model parameters.
        parameters = _configuration_hash(
            self.templates,
            ExecutionCostModel(Decimal(0), Decimal(0), Decimal(0)),
            Decimal(0),
            QueueModel.CONSERVATIVE,
        )
        return json.dumps(
            {
                "schema_version": 1,
                "model_id": self.model_id.value,
                "version": self.version.value,
                "hypothesis_id": self.hypothesis_id.value,
                "training_end": self.training_end.isoformat(),
                "frozen_at": self.frozen_at.isoformat(),
                "parameters_hash": parameters,
                "parameters": replay_policy_parameters(self.templates),
                "authority": "research",
            },
            sort_keys=True,
            separators=(",", ":"),
            default=_json,
        )

    def fingerprint(self) -> str:
        return hashlib.sha256(self.artifact_json().encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ModelComparison:
    champion_hash: str
    challenger_hash: str
    champion: BotReplayResult
    challenger: BotReplayResult
    decision_differences: int
    net_pnl_difference: Decimal | None
    drawdown_difference: Decimal | None
    promotion_available: bool = False

    def digest(self) -> str:
        payload = json.dumps(
            {
                "version": "model-comparison-v1",
                "champion_hash": self.champion_hash,
                "challenger_hash": self.challenger_hash,
                "champion_replay": self.champion.digest(),
                "challenger_replay": self.challenger.digest(),
                "decision_differences": self.decision_differences,
                "net_pnl_difference": str(self.net_pnl_difference)
                if self.net_pnl_difference is not None
                else None,
                "drawdown_difference": str(self.drawdown_difference)
                if self.drawdown_difference is not None
                else None,
                "promotion_available": False,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()


def _risk_policy(template: FinancialDecisionRequest) -> tuple[object, ...]:
    return (
        template.requested_quantity,
        template.edge_config.per_contract_cost,
        template.risk_limits,
        template.portfolio_limits,
        template.kelly_fraction,
        template.maximum_account_age_ms,
        template.maximum_decision_uncertainty,
        template.maximum_reference_disagreement,
        template.maximum_maker_disagreement,
        template.portfolio_snapshot.kill_switch_active,
        template.portfolio_memberships,
        template.joint_outcomes,
        template.outcome_space_verified,
        template.mapping_approved,
        template.mapping_penalty,
    )


@decimal_calculation
def compare_models(
    recording: tuple[RecordedEvent, ...],
    champion: ResearchModel,
    challenger: ResearchModel,
    *,
    starting_balance: Decimal,
    costs: ExecutionCostModel,
    queue_model: QueueModel = QueueModel.CONSERVATIVE,
) -> ModelComparison:
    """Isolated accounts, identical data/costs and risk policies, frozen before evaluation.

    Caller timestamps assert training provenance; hashes cannot independently
    authenticate it. This function cannot change the champion or authorize any
    strategy, even when the challenger wins. No fit occurs inside evaluation.
    """
    if not isinstance(champion, ResearchModel) or not isinstance(challenger, ResearchModel):
        raise ChallengerError("Comparison requires two frozen research models")
    if (
        type(recording) is not tuple
        or not recording
        or any(not isinstance(item, RecordedEvent) for item in recording)
    ):
        raise ChallengerError("Comparison requires an immutable recording")
    starts_at = min(item.at for item in recording)
    if champion.frozen_at >= starts_at or challenger.frozen_at >= starts_at:
        raise ChallengerError("Both models must be frozen before evaluation data begins")
    champion_policies = {item.market: item for item in champion.templates}
    challenger_policies = {item.market: item for item in challenger.templates}
    if champion_policies.keys() != challenger_policies.keys() or any(
        _risk_policy(template) != _risk_policy(challenger_policies[market])
        for market, template in champion_policies.items()
    ):
        raise ChallengerError("A comparison cannot change market scope or shared risk policies")
    champion_hash, challenger_hash = champion.fingerprint(), challenger.fingerprint()
    if champion_hash == challenger_hash:
        raise ChallengerError("Champion and challenger artifacts must be distinct")
    before = champion.fingerprint()
    first = run_bot_recording(
        recording,
        champion.templates,
        starting_balance=starting_balance,
        costs=costs,
        queue_model=queue_model,
    )
    second = run_bot_recording(
        recording,
        challenger.templates,
        starting_balance=starting_balance,
        costs=costs,
        queue_model=queue_model,
    )
    if champion.fingerprint() != before or first.recording_hash != second.recording_hash:
        raise ChallengerError("Immutable champion or shared replay evidence changed")
    differences = sum(
        left != right for left, right in zip(first.decisions, second.decisions, strict=True)
    )
    net_difference = (
        second.final_net_pnl - first.final_net_pnl
        if first.final_net_pnl is not None and second.final_net_pnl is not None
        else None
    )
    return ModelComparison(
        champion_hash,
        challenger_hash,
        first,
        second,
        differences,
        net_difference,
        second.maximum_drawdown - first.maximum_drawdown
        if not first.unavailable_equity_marks and not second.unavailable_equity_marks
        else None,
    )
