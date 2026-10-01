"""Versioned recorded data -> audited simulation -> attributed research evidence."""

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.events import MarketDataQuote
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Price, Venue
from susqali.research.challengers import ChallengerError, ResearchModel
from susqali.research.measurements import (
    ExecutionAttributionReport,
    ExecutionObservation,
    HorizonMarkout,
    measure_markouts,
    summarize_executions,
    validate_markout_policy,
)
from susqali.research.temporal import (
    PriceSample,
    TimeSplitReport,
    build_lag_pairs,
    evaluate_time_split,
)
from susqali.risk.portfolio import ContractSide
from susqali.simulation.bot import ExecutionCostModel
from susqali.simulation.fills import QueueModel
from susqali.simulation.recorded import RecordedEvent, load_bot_recording
from susqali.simulation.runner import BotReplayResult, _json, run_bot_recording


@dataclass(frozen=True, slots=True)
class MeasurementPolicy:
    horizons_ms: tuple[int, ...]
    maximum_delay_ms: int
    maximum_age_ms: int

    def __post_init__(self) -> None:
        validate_markout_policy(self.horizons_ms, self.maximum_delay_ms, self.maximum_age_ms)
        object.__setattr__(self, "horizons_ms", tuple(sorted(self.horizons_ms)))


@dataclass(frozen=True, slots=True)
class ReplayResearchReport:
    source_file_hash: str
    model: ResearchModel
    replay: BotReplayResult
    observations: tuple[ExecutionObservation, ...]
    markouts: tuple[tuple[Identifier, tuple[HorizonMarkout, ...]], ...]
    attribution: ExecutionAttributionReport
    price_samples: tuple[PriceSample, ...]
    starting_balance: Decimal
    costs: ExecutionCostModel
    queue_model: QueueModel
    measurement_policy: MeasurementPolicy

    @property
    def model_hash(self) -> str:
        return self.model.fingerprint()

    def artifact_json(self) -> str:
        """Public/synthetic evidence summary, not raw account snapshots or credentials."""
        return json.dumps(
            {
                "schema_version": 1,
                "authority": "research",
                "promotion_available": False,
                "source_file_hash": self.source_file_hash,
                "model_hash": self.model_hash,
                "model_artifact": json.loads(self.model.artifact_json()),
                "simulated_starting_balance": self.starting_balance,
                "costs": asdict(self.costs),
                "queue_model": self.queue_model.value,
                "measurement_policy": asdict(self.measurement_policy),
                "probability_rounding": "half-even to 18 decimal places",
                "measurement_clock": "recorded event availability (never before wire receipt)",
                "research_midpoint_rounding": "floor half ticks to canonical millionths",
                "recording_hash": self.replay.recording_hash,
                "configuration_hash": self.replay.config_hash,
                "replay_digest": self.replay.digest(),
                "unavailable_equity_marks": self.replay.unavailable_equity_marks,
                "attribution": asdict(self.attribution),
                "markouts": [
                    (identifier.value, [asdict(mark) for mark in marks])
                    for identifier, marks in self.markouts
                ],
                "price_sample_count": len(self.price_samples),
                "unavailable_markouts": sum(
                    mark.reason != "measured" for _, marks in self.markouts for mark in marks
                ),
            },
            sort_keys=True,
            separators=(",", ":"),
            default=_json,
        )

    def digest(self) -> str:
        return hashlib.sha256(self.artifact_json().encode()).hexdigest()


def _usable_quotes(
    events: tuple[RecordedEvent, ...], maximum_age_ms: int
) -> tuple[MarketDataQuote, ...]:
    state = CanonicalMarketState()
    quotes: list[MarketDataQuote] = []
    seen: set[Identifier] = set()
    settled = set()
    for event in events:
        if event.event_id in seen:
            continue  # Whole-recording identity/clock validation already ran in the bot.
        seen.add(event.event_id)
        if event.kind == "settlement":
            settled.add(event.market)
        elif event.kind == "disconnect":
            assert event.venue is not None and event.venue_market_id is not None
            state = state.invalidate_stream(event.venue, event.venue_market_id)
        elif event.quote is not None and event.market not in settled:
            state = (
                state.accept_snapshot(event.quote)
                if event.kind == "snapshot"
                else state.accept_update(event.quote)
            )
            accepted = state.quote(event.quote.venue, event.quote.venue_market_id)
            if accepted == event.quote and accepted.is_fresh(event.at, maximum_age_ms):
                # The replay cannot use a quote before its recorded availability,
                # even when the wire receipt timestamp precedes processing.
                quotes.append(replace(accepted, received_timestamp=event.at))
    return tuple(quotes)


@decimal_calculation
def replay_research(
    path: Path,
    model: ResearchModel,
    *,
    starting_balance: Decimal,
    costs: ExecutionCostModel,
    queue_model: QueueModel = QueueModel.CONSERVATIVE,
    horizons_ms: tuple[int, ...] = (1000, 5000, 30000, 300000, 3600000),
    maximum_delay_ms: int = 1000,
    maximum_age_ms: int = 5000,
) -> ReplayResearchReport:
    if not isinstance(model, ResearchModel):
        raise ChallengerError("Research replay requires a frozen model artifact")
    measurement_policy = MeasurementPolicy(horizons_ms, maximum_delay_ms, maximum_age_ms)
    events, source_hash = load_bot_recording(path)
    if model.frozen_at >= min(event.at for event in events):
        raise ChallengerError("Research model must be frozen before the recording begins")
    replay = run_bot_recording(
        events,
        model.templates,
        starting_balance=starting_balance,
        costs=costs,
        queue_model=queue_model,
    )
    quotes = _usable_quotes(events, maximum_age_ms)
    by_id = {event.event_id: event for event in events}
    observations: list[ExecutionObservation] = []
    markouts: list[tuple[Identifier, tuple[HorizonMarkout, ...]]] = []
    for recorded_decision in replay.decisions:
        if recorded_decision.fill is None:
            continue
        event = by_id[recorded_decision.event_id]
        decision = recorded_decision.financial_decision
        if (
            decision is None
            or decision.intent is None
            or decision.reference is None
            or decision.reference.fair_probability is None
        ):
            raise ChallengerError("Simulated fill lacks attributable financial decision evidence")
        intent = decision.intent
        if len(intent.opportunity.required_legs) != 1:
            raise ChallengerError("Attribution currently supports single-leg simulated intents")
        leg = intent.opportunity.required_legs[0]
        settlements = [
            item
            for item in events
            if item.market == event.market and item.kind == "settlement" and item.at >= event.at
        ]
        settlement = settlements[0] if settlements else None
        observation = ExecutionObservation(
            event.event_id,
            intent.timing_intent.strategy_id,
            Identifier(intent.opportunity.detector_name),
            Identifier(intent.opportunity.detector_version),
            event.market,
            leg.venue_market_id,
            ContractSide(intent.side.value),
            event.at,
            recorded_decision.fill,
            decision.reference.fair_probability.quantize(Decimal("1e-18")),
            costs.entry_cost(recorded_decision.fill.filled_quantity),
            costs.settlement_cost(recorded_decision.fill.filled_quantity),
            settlement.outcome_yes if settlement is not None else None,
            settlement.at if settlement is not None else None,
        )
        observations.append(observation)
        markouts.append(
            (
                event.event_id,
                measure_markouts(
                    observation,
                    quotes,
                    horizons_ms=horizons_ms,
                    maximum_delay_ms=maximum_delay_ms,
                    maximum_age_ms=maximum_age_ms,
                ),
            )
        )
    samples = tuple(
        PriceSample(
            quote.event_id,
            quote.market,
            quote.venue,
            quote.received_timestamp,
            Price((quote.best_bid.ticks + quote.best_ask.ticks) // 2),
        )
        for quote in quotes
        if quote.best_bid is not None
        and quote.best_ask is not None
        and quote.bid_size > 0
        and quote.ask_size > 0
    )
    attribution = summarize_executions(tuple(observations))
    if replay.final_net_pnl is not None and attribution.settled_net_pnl != replay.final_net_pnl:
        raise ChallengerError("Attributed net P&L does not reconcile to the replay account")
    return ReplayResearchReport(
        source_hash,
        model,
        replay,
        tuple(observations),
        tuple(markouts),
        attribution,
        samples,
        starting_balance,
        costs,
        queue_model,
        measurement_policy,
    )


@dataclass(frozen=True, slots=True)
class LeadLagResearchReport:
    dataset_hash: str
    source: Venue
    target: Venue
    interval_ms: int
    lag_ms: int
    time_split: TimeSplitReport


def research_lead_lag(
    report: ReplayResearchReport,
    *,
    source: Venue,
    target: Venue,
    interval_ms: int,
    lag_ms: int,
    split_at: datetime,
    evaluation_end: datetime,
    embargo_ms: int = 0,
    minimum_samples: int = 30,
) -> LeadLagResearchReport:
    """Version-bind availability-time midpoint research; half ticks are floored on ingestion."""
    if not isinstance(report, ReplayResearchReport):
        raise ChallengerError("Lead-lag study requires versioned replay evidence")
    pairs = build_lag_pairs(
        report.price_samples, source=source, target=target, interval_ms=interval_ms, lag_ms=lag_ms
    )
    split = evaluate_time_split(
        pairs,
        split_at=split_at,
        evaluation_end=evaluation_end,
        embargo_ms=embargo_ms,
        minimum_samples=minimum_samples,
    )
    return LeadLagResearchReport(report.digest(), source, target, interval_ms, lag_ms, split)
