"""Exact fill P&L decomposition and time-bounded executable-side markouts."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.events import MarketDataQuote
from susqali.domain.values import Identifier, MarketKey, Price, Venue, utc
from susqali.research.attribution import (
    AttributionError,
    CalibrationBucket,
    DetectorAttribution,
    TradeAttribution,
    _bounded,
    calibration_buckets,
    summarize_attribution,
)
from susqali.risk.portfolio import ContractSide
from susqali.simulation.fills import FillResult


@dataclass(frozen=True, slots=True)
class ExecutionObservation:
    observation_id: Identifier
    strategy_id: Identifier
    detector_name: Identifier
    detector_version: Identifier
    market: MarketKey
    venue_market_id: Identifier
    side: ContractSide
    filled_at: datetime
    fill: FillResult
    probability_yes: Decimal
    entry_fee: Decimal
    settlement_fee: Decimal
    outcome_yes: bool | None = None
    settled_at: datetime | None = None

    def __post_init__(self) -> None:
        if (
            not all(
                isinstance(value, Identifier)
                for value in (
                    self.observation_id,
                    self.strategy_id,
                    self.detector_name,
                    self.detector_version,
                    self.venue_market_id,
                )
            )
            or not isinstance(self.market, MarketKey)
            or not isinstance(self.side, ContractSide)
        ):
            raise AttributionError("Execution attribution requires canonical identities")
        object.__setattr__(self, "filled_at", utc(self.filled_at))
        if not isinstance(self.fill, FillResult):
            raise AttributionError("Execution attribution requires validated fill evidence")
        if not _bounded(self.probability_yes) or not 0 <= self.probability_yes <= 1:
            raise AttributionError("Probability must be a bounded Decimal within [0, 1]")
        if any(not _bounded(value) or value < 0 for value in (self.entry_fee, self.settlement_fee)):
            raise AttributionError("Fees must be bounded nonnegative Decimals")
        if self.outcome_yes is not None and type(self.outcome_yes) is not bool:
            raise AttributionError("Settlement outcome must be explicit")
        if (self.outcome_yes is None) != (self.settled_at is None):
            raise AttributionError("Outcome and settlement time must be supplied together")
        if self.settled_at is not None:
            object.__setattr__(self, "settled_at", utc(self.settled_at))
            if self.settled_at < self.filled_at:
                raise AttributionError("Settlement cannot precede execution")
        if self.fill.filled_quantity.units == 0 and (self.entry_fee or self.settlement_fee):
            raise AttributionError("Unfilled execution cannot incur per-fill fees")


@dataclass(frozen=True, slots=True)
class PnlDecomposition:
    observation_id: Identifier
    expected_gross_pnl: Decimal
    entry_fee: Decimal
    reserved_settlement_fee: Decimal
    expected_net_pnl: Decimal
    realized_gross_pnl: Decimal | None
    realized_net_pnl: Decimal | None
    realized_net_edge_per_share: Decimal | None
    outcome_surprise_pnl: Decimal | None


@decimal_calculation
def decompose_pnl(observation: ExecutionObservation) -> PnlDecomposition:
    if not isinstance(observation, ExecutionObservation):
        raise AttributionError("P&L decomposition requires validated execution evidence")
    quantity = Decimal(observation.fill.filled_quantity.units)
    probability = (
        observation.probability_yes
        if observation.side is ContractSide.YES
        else 1 - observation.probability_yes
    )
    expected = quantity * probability - observation.fill.total_cost
    expected_net = expected - observation.entry_fee - observation.settlement_fee
    realized = net = edge = surprise = None
    if observation.outcome_yes is not None:
        won = observation.outcome_yes == (observation.side is ContractSide.YES)
        realized = (quantity if won else Decimal(0)) - observation.fill.total_cost
        net = realized - observation.entry_fee - observation.settlement_fee
        edge = net / quantity if quantity else None
        surprise = realized - expected
    return PnlDecomposition(
        observation.observation_id,
        expected,
        observation.entry_fee,
        observation.settlement_fee,
        expected_net,
        realized,
        net,
        edge,
        surprise,
    )


@dataclass(frozen=True, slots=True)
class HorizonMarkout:
    horizon_ms: int
    quote_event_id: Identifier | None
    executable_price: Price | None
    gross_per_share: Decimal | None
    entry_fee_adjusted_pnl: Decimal | None
    reason: str


@decimal_calculation
def measure_markouts(
    observation: ExecutionObservation,
    quotes: tuple[MarketDataQuote, ...],
    *,
    horizons_ms: tuple[int, ...] = (1000, 5000, 30000, 300000, 3600000),
    maximum_delay_ms: int = 1000,
    maximum_age_ms: int = 5000,
) -> tuple[HorizonMarkout, ...]:
    """Use first healthy matching quote received at/after each horizon within tolerance.

    Quotes received after settlement or with future source timestamps are not
    usable marks. Missing evidence is reported rather than interpolated.
    Prices are the token's executable liquidation side, not midpoints.
    """
    if not isinstance(observation, ExecutionObservation):
        raise AttributionError("Markouts require validated execution evidence")
    if (
        type(quotes) is not tuple
        or len(quotes) > 10000
        or any(not isinstance(item, MarketDataQuote) for item in quotes)
    ):
        raise AttributionError("Markout quotes must be immutable canonical evidence")
    seen: dict[tuple[Venue, Identifier, Identifier], MarketDataQuote] = {}
    for quote in quotes:
        key = (quote.venue, quote.venue_market_id, quote.event_id)
        if key in seen and seen[key] != quote:
            raise AttributionError("Conflicting markout quote identity")
        seen[key] = quote
    validate_markout_policy(horizons_ms, maximum_delay_ms, maximum_age_ms)
    results: list[HorizonMarkout] = []
    for horizon in sorted(horizons_ms):
        target = observation.filled_at + timedelta(milliseconds=horizon)
        candidates = sorted(
            (
                quote
                for quote in seen.values()
                if (
                    quote.market == observation.market
                    and quote.venue is Venue.SUSQ
                    and quote.venue_market_id == observation.venue_market_id
                    and target
                    <= quote.received_timestamp
                    <= target + timedelta(milliseconds=maximum_delay_ms)
                    and (
                        observation.settled_at is None
                        or quote.received_timestamp < observation.settled_at
                    )
                    and quote.is_fresh(quote.received_timestamp, maximum_age_ms)
                )
            ),
            key=lambda quote: (quote.received_timestamp, quote.event_id.value),
        )
        usable = [
            quote
            for quote in candidates
            if (
                quote.best_bid is not None
                and quote.bid_size >= observation.fill.filled_quantity.units
                if observation.side is ContractSide.YES
                else quote.best_ask is not None
                and quote.ask_size >= observation.fill.filled_quantity.units
            )
        ]
        if not observation.fill.filled_quantity.units or not usable:
            results.append(
                HorizonMarkout(
                    horizon,
                    None,
                    None,
                    None,
                    None,
                    "unfilled"
                    if not observation.fill.filled_quantity.units
                    else "evidence_missing",
                )
            )
            continue
        quote = usable[0]
        price = (
            quote.best_bid
            if observation.side is ContractSide.YES
            else (quote.best_ask.complement() if quote.best_ask is not None else None)
        )
        assert price is not None and observation.fill.execution_price is not None
        gross = price.decimal() - observation.fill.execution_price.decimal()
        net = gross * observation.fill.filled_quantity.units - observation.entry_fee
        results.append(HorizonMarkout(horizon, quote.event_id, price, gross, net, "measured"))
    return tuple(results)


def validate_markout_policy(
    horizons_ms: tuple[int, ...], maximum_delay_ms: int, maximum_age_ms: int
) -> None:
    if (
        type(horizons_ms) is not tuple
        or not horizons_ms
        or len(horizons_ms) > 32
        or any(type(item) is not int or not 0 < item <= 604800000 for item in horizons_ms)
        or len(set(horizons_ms)) != len(horizons_ms)
        or type(maximum_delay_ms) is not int
        or not 0 <= maximum_delay_ms <= 60000
        or type(maximum_age_ms) is not int
        or not 0 < maximum_age_ms <= 60000
    ):
        raise AttributionError(
            "Markout horizons and tolerances must be bounded integer milliseconds"
        )


@dataclass(frozen=True, slots=True)
class ExecutionAttributionReport:
    detectors: tuple[DetectorAttribution, ...]
    calibration: tuple[CalibrationBucket, ...]
    observations: int
    duplicate_deliveries: int
    unsettled_observations: int
    expected_net_pnl: Decimal
    settled_net_pnl: Decimal


@decimal_calculation
def summarize_executions(
    observations: tuple[ExecutionObservation, ...],
) -> ExecutionAttributionReport:
    """Deduplicate immutable observation IDs before scoring or summing fill P&L.

    Settled P&L is explicitly partial when unsettled_observations is nonzero.
    Probability scoring counts observations, not independent markets. Reported
    per-share expected edge is quantized to 18 decimal places at this boundary.
    """
    if (
        type(observations) is not tuple
        or len(observations) > 10000
        or any(not isinstance(item, ExecutionObservation) for item in observations)
    ):
        raise AttributionError("Execution summaries require bounded immutable observations")
    seen: dict[Identifier, ExecutionObservation] = {}
    orders: set[Identifier] = set()
    duplicates = 0
    for observation in observations:
        if observation.observation_id in seen:
            if seen[observation.observation_id] != observation:
                raise AttributionError("Conflicting execution observation identity")
            duplicates += 1
        else:
            if observation.fill.order_id in orders:
                raise AttributionError(
                    "Only one terminal simulated fill per order may be attributed"
                )
            orders.add(observation.fill.order_id)
            seen[observation.observation_id] = observation
    records: list[TradeAttribution] = []
    expected_total = settled_total = Decimal(0)
    unsettled = 0
    for observation in sorted(seen.values(), key=lambda item: item.observation_id.value):
        pnl = decompose_pnl(observation)
        expected_total += pnl.expected_net_pnl
        settled_total += pnl.realized_net_pnl if pnl.realized_net_pnl is not None else Decimal(0)
        unsettled += observation.outcome_yes is None
        price = observation.fill.execution_price
        yes_price = (
            price.complement()
            if price is not None and observation.side is ContractSide.NO
            else price
        )
        quantity = observation.fill.filled_quantity.units
        expected_edge = (
            (pnl.expected_net_pnl / quantity).quantize(Decimal("1e-18")) if quantity else Decimal(0)
        )
        records.append(
            TradeAttribution(
                observation.strategy_id,
                observation.detector_name.value,
                observation.detector_version.value,
                observation.side,
                observation.fill.requested_quantity,
                observation.fill.filled_quantity,
                expected_edge,
                pnl.realized_net_pnl if pnl.realized_net_pnl is not None else Decimal(0),
                yes_price,
                None,
                observation.probability_yes,
                observation.outcome_yes,
            )
        )
    return ExecutionAttributionReport(
        summarize_attribution(tuple(records)),
        calibration_buckets(tuple(records)),
        len(seen),
        duplicates,
        unsettled,
        expected_total,
        settled_total,
    )
