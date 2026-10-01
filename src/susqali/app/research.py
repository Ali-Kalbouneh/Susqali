"""Application bridge to explicit offline research policies and frozen typed models."""

from pathlib import Path

from susqali.operations.config import AppConfig, ConfigurationError, Mode
from susqali.operations.research_config import ResearchConfig
from susqali.research.challengers import ResearchModel
from susqali.research.replay import ReplayResearchReport, replay_research


def run_recorded_research(
    path: Path, model: ResearchModel, app: AppConfig, research: ResearchConfig
) -> ReplayResearchReport:
    """No model fitting, artifact publication, networking or live authority."""
    if (
        not isinstance(app, AppConfig)
        or app.mode not in (Mode.RESEARCH, Mode.BACKTEST, Mode.REPLAY)
        or not isinstance(research, ResearchConfig)
    ):
        raise ConfigurationError("Recorded research requires an explicit offline configuration")
    return replay_research(
        path,
        model,
        starting_balance=research.simulated_starting_balance,
        costs=research.costs,
        queue_model=research.queue_model,
        horizons_ms=research.measurement.horizons_ms,
        maximum_delay_ms=research.measurement.maximum_delay_ms,
        maximum_age_ms=research.measurement.maximum_age_ms,
    )
