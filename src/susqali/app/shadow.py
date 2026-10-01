"""Fail-closed whole-system shadow replay bridge; no network or order writer."""

from dataclasses import replace
from decimal import Decimal

from susqali.finance.decision import FinancialDecisionRequest
from susqali.operations.config import AppConfig, ConfigurationError, Mode
from susqali.simulation.bot import ExecutionCostModel
from susqali.simulation.fills import QueueModel
from susqali.simulation.recorded import RecordedEvent
from susqali.simulation.runner import BotReplayResult, run_bot_recording


def run_unapproved_shadow(
    events: tuple[RecordedEvent, ...],
    templates: tuple[FinancialDecisionRequest, ...],
    *,
    app: AppConfig,
    starting_balance: Decimal,
    costs: ExecutionCostModel,
    queue_model: QueueModel = QueueModel.CONSERVATIVE,
) -> BotReplayResult:
    """Exercise recording/state/decision/accounting with mappings hard disabled.

    Cash is explicitly hypothetical. This bridge cannot approve a mapping, assert
    real account reconciliation, generate live fills or confer shadow readiness.
    """
    if not isinstance(app, AppConfig) or app.mode is not Mode.SHADOW:
        raise ConfigurationError("Shadow bridge requires explicit shadow mode")
    policies = tuple(replace(template, mapping_approved=False) for template in templates)
    return run_bot_recording(
        events, policies, starting_balance=starting_balance, costs=costs, queue_model=queue_model
    )
