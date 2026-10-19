"""Event-driven simulated trading with one cash/position writer and terminal settlement."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from susqali.domain.arithmetic import decimal_calculation
from susqali.domain.events import MarketDataQuote
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, MarketKey, Venue
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderState, transition_order
from susqali.execution.state_store import AccountSnapshot, PositionRecord, SQLiteStateStore
from susqali.finance.decision import (
    FinanceDisposition,
    FinancialDecision,
    FinancialDecisionRequest,
    evaluate_financial_decision,
)
from susqali.risk.engine import MarketExposure, RiskSnapshot, _amount
from susqali.risk.portfolio import ContractSide, PortfolioPosition, PortfolioSnapshot
from susqali.simulation.bot import BotSimulationError, ExecutionCostModel
from susqali.simulation.fills import FillResult, QueueModel, SimulatedOrder, simulate_fill
from susqali.simulation.recorded import RecordedEvent
from susqali.strategy.timing import DecisionHistory, ExecutionStyle


def _json(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, frozenset):
        return sorted(item.stable_key() for item in value)
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError("Unsupported simulation artifact value")


@dataclass(frozen=True, slots=True)
class HeldLot:
    position: PortfolioPosition
    venue_market_id: Identifier
    entry_fee: Decimal
    settlement_fee: Decimal


@dataclass(frozen=True, slots=True)
class SimulatedDecision:
    event_id: Identifier
    reason: str
    disposition: str
    fill: FillResult | None = None
    financial_decision: FinancialDecision | None = None


@dataclass(frozen=True, slots=True)
class BotReplayResult:
    config_hash: str
    recording_hash: str
    decisions: tuple[SimulatedDecision, ...]
    snapshots: tuple[tuple[Identifier, AccountSnapshot], ...]
    duplicates: int
    cash: Decimal
    final_net_pnl: Decimal | None
    maximum_drawdown: Decimal
    orders_submitted: int = 0
    unavailable_equity_marks: int = 0

    def digest(self) -> str:
        artifact = asdict(self)
        # These recordings predate explicit trade actions. Preserve their
        # canonical BUY-only format; sale-enabled policies have distinct hashes.
        for decision in artifact["decisions"]:
            financial = decision.get("financial_decision")
            if (
                financial is not None
                and financial.get("intent") is not None
                and financial["intent"]["action"] == "buy"
            ):
                del financial["intent"]["action"]
        # Preserve the versioned replay format for pre-admission recordings.
        # Real admission evidence remains included and changes the digest.
        for _, snapshot in artifact["snapshots"]:
            for order in snapshot["orders"]:
                if order["accepted_quantity"] is None:
                    del order["accepted_quantity"]
        payload = json.dumps(artifact, sort_keys=True, separators=(",", ":"), default=_json)
        return hashlib.sha256(payload.encode()).hexdigest()


def _quote(state: CanonicalMarketState, market: MarketKey) -> MarketDataQuote | None:
    quotes = [
        stream.quote
        for stream in state.streams
        if stream.market == market
        and stream.key.venue is Venue.SUSQ
        and stream.synchronized
        and stream.quote is not None
    ]
    return quotes[0] if len(quotes) == 1 else None


def replay_policy_parameters(
    templates: tuple[FinancialDecisionRequest, ...],
) -> list[dict[str, object]]:
    """Public immutable policy only: omit quote state and all account/timing snapshots."""
    dynamic = {
        "state",
        "evaluated_at",
        "observation_id",
        "decision_history",
        "risk_snapshot",
        "portfolio_snapshot",
        "account_as_of",
        "account_reconciled",
        "has_conflicting_order",
    }
    return [
        {
            **{
                key: value
                for key, value in asdict(template).items()
                if key not in dynamic and not (key == "allow_position_exits" and value is False)
            },
            "kill_switch_active": template.portfolio_snapshot.kill_switch_active,
        }
        for template in sorted(templates, key=lambda item: item.market.stable_key())
    ]


def _configuration_hash(
    templates: tuple[FinancialDecisionRequest, ...],
    costs: ExecutionCostModel,
    starting_balance: Decimal,
    queue_model: QueueModel,
) -> str:
    payload = json.dumps(
        {
            "version": "bot-replay-v2",
            "templates": replay_policy_parameters(templates),
            "costs": asdict(costs),
            "starting_balance": starting_balance,
            "queue_model": queue_model,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=_json,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _break_persistence(histories: dict[MarketKey, DecisionHistory]) -> None:
    # An outage invalidates accumulated evidence but does not waive debounce.
    for market, history in histories.items():
        histories[market] = DecisionHistory(last_intent_at=history.last_intent_at)


def _marked_equity(
    state: CanonicalMarketState,
    lots: list[HeldLot],
    cash: Decimal,
    at: datetime,
    policies: dict[MarketKey, FinancialDecisionRequest],
    used_depth: dict[tuple[Identifier, Identifier, ContractSide], int],
) -> Decimal | None:
    """Executable-side marks; unavailable evidence never invents a portfolio value."""
    equity = cash - sum((lot.settlement_fee for lot in lots), Decimal(0))
    held: dict[tuple[MarketKey, ContractSide], Decimal] = {}
    for lot in lots:
        key = (lot.position.market, lot.position.side)
        held[key] = held.get(key, Decimal(0)) + Decimal(lot.position.quantity.units)
    for lot in lots:
        book = _quote(state, lot.position.market)
        if (
            book is None
            or not book.is_fresh(at, policies[lot.position.market].edge_config.maximum_age_ms)
            or book.best_bid is None
            or book.best_ask is None
            or book.venue_market_id != lot.venue_market_id
        ):
            return None
        # NO buys consume the YES bid; YES buys consume the NO liquidation ask.
        opposite = ContractSide.NO if lot.position.side is ContractSide.YES else ContractSide.YES
        consumed = used_depth.get((book.venue_market_id, book.event_id, opposite), 0)
        available = (
            book.bid_size if lot.position.side is ContractSide.YES else book.ask_size
        ) - consumed
        if available < held[(lot.position.market, lot.position.side)]:
            return None
        mark = (
            book.best_bid if lot.position.side is ContractSide.YES else book.best_ask.complement()
        )
        equity += mark.decimal() * Decimal(lot.position.quantity.units)
    return equity


@decimal_calculation
def run_bot_recording(
    events: tuple[RecordedEvent, ...],
    templates: tuple[FinancialDecisionRequest, ...],
    *,
    starting_balance: Decimal,
    costs: ExecutionCostModel,
    queue_model: QueueModel = QueueModel.CONSERVATIVE,
) -> BotReplayResult:
    """Carry unsettled holdings and fees through the real decision/risk code.

    Taker orders fill once against recorded depth; any remainder is immediately
    cancelled in the simulated venue. Maker decisions wait for a later flow model.
    Recovery is deterministic replay of the immutable recording from its start.
    """
    if (
        type(events) is not tuple
        or not events
        or len(events) > 10_000
        or any(not isinstance(item, RecordedEvent) for item in events)
    ):
        raise BotSimulationError("Bot replay requires a bounded immutable recording")
    if (
        type(templates) is not tuple
        or not templates
        or any(not isinstance(item, FinancialDecisionRequest) for item in templates)
    ):
        raise BotSimulationError("Bot replay requires validated decision templates")
    if not _amount(starting_balance):
        raise BotSimulationError("Initial cash must be a finite nonnegative Decimal")
    if not isinstance(costs, ExecutionCostModel) or not isinstance(queue_model, QueueModel):
        raise BotSimulationError("Bot replay requires explicit cost and queue models")
    policies = {template.market: template for template in templates}
    if len(policies) != len(templates):
        raise BotSimulationError("Only one strategy template per market is supported")
    for template in templates:
        if template.portfolio_snapshot.positions or template.risk_snapshot.contract_exposures:
            raise BotSimulationError("Recording must start from a flat account")
        allowance = template.edge_config.per_contract_cost * Decimal(
            template.requested_quantity.units
        )
        if (
            costs.entry_cost(template.requested_quantity)
            + costs.settlement_cost(template.requested_quantity)
            > allowance
        ):
            raise BotSimulationError("Simulated fees exceed the decision's reserved cost allowance")

    state = CanonicalMarketState()
    cash = starting_balance
    peak_equity = starting_balance
    maximum_drawdown = Decimal(0)
    unavailable_equity_marks = 0
    lots: list[HeldLot] = []
    orders: list[OrderState] = []
    snapshots: list[tuple[Identifier, AccountSnapshot]] = []
    decisions: list[SimulatedDecision] = []
    seen: dict[Identifier, RecordedEvent] = {}
    histories: dict[MarketKey, DecisionHistory] = {}
    settled: dict[MarketKey, bool] = {}
    used_depth: dict[tuple[Identifier, Identifier, ContractSide], int] = {}
    previous_time: datetime | None = None
    duplicates = 0
    for event in events:
        if event.event_id in seen:
            if seen[event.event_id] != event:
                raise BotSimulationError("Conflicting duplicate recording identity")
            duplicates += 1
            continue
        seen[event.event_id] = event
        if previous_time is not None and event.at <= previous_time:
            raise BotSimulationError("Recording event times must increase strictly")
        previous_time = event.at
        if event.market not in policies:
            raise BotSimulationError("Recording market lacks a configured strategy")
        template = policies[event.market]
        if event.kind in ("snapshot", "update"):
            assert event.quote is not None
            state = (
                state.accept_snapshot(event.quote)
                if event.kind == "snapshot"
                else state.accept_update(event.quote)
            )
            if state.quote(event.quote.venue, event.quote.venue_market_id) is None:
                _break_persistence(histories)
        elif event.kind == "disconnect":
            assert event.venue is not None and event.venue_market_id is not None
            state = state.invalidate_stream(event.venue, event.venue_market_id)
            _break_persistence(histories)
        elif event.kind == "settlement":
            assert event.outcome_yes is not None
            if event.market in settled and settled[event.market] != event.outcome_yes:
                raise BotSimulationError("Settlement outcome conflicts with settled evidence")
            settled[event.market] = event.outcome_yes
            retained: list[HeldLot] = []
            for lot in lots:
                if lot.position.market == event.market:
                    wins = event.outcome_yes == (lot.position.side is ContractSide.YES)
                    cash += Decimal(lot.position.quantity.units if wins else 0) - lot.settlement_fee
                else:
                    retained.append(lot)
            lots = retained
        elif event.kind == "evaluate":
            if event.market in settled:
                decisions.append(SimulatedDecision(event.event_id, "market_settled", "reject"))
            else:
                # Even a flat portfolio must discard a signal streak when its
                # market evidence becomes stale or incomplete.
                for venue in (Venue.KALSHI, Venue.POLYMARKET, Venue.SUSQ):
                    quotes = [
                        stream.quote
                        for stream in state.streams
                        if stream.market == event.market
                        and stream.key.venue is venue
                        and stream.synchronized
                        and stream.quote is not None
                    ]
                    age_limit = (
                        template.edge_config.maximum_age_ms
                        if venue is Venue.SUSQ
                        else template.reference_config.maximum_age_ms
                    )
                    if len(quotes) != 1 or not quotes[0].is_fresh(event.at, age_limit):
                        _break_persistence(histories)
                        break
                reserved = sum((lot.settlement_fee for lot in lots), Decimal(0))
                equity = _marked_equity(state, lots, cash, event.at, policies, used_depth)
                if equity is None:
                    _break_persistence(histories)
                    decisions.append(
                        SimulatedDecision(event.event_id, "held_position_quote_unusable", "reject")
                    )
                else:
                    peak_equity = max(peak_equity, equity)
                    maximum_drawdown = max(maximum_drawdown, peak_equity - equity)
                    exposures: dict[MarketKey, Decimal] = {}
                    for lot in lots:
                        exposures[lot.position.market] = (
                            exposures.get(lot.position.market, Decimal(0)) + lot.position.cost
                        )
                    effective_state = state
                    target = _quote(state, event.market)
                    if target is not None:
                        yes_used = used_depth.get(
                            (target.venue_market_id, target.event_id, ContractSide.YES), 0
                        )
                        no_used = used_depth.get(
                            (target.venue_market_id, target.event_id, ContractSide.NO), 0
                        )
                        target = replace(
                            target,
                            ask_size=max(Decimal(0), target.ask_size - yes_used),
                            bid_size=max(Decimal(0), target.bid_size - no_used),
                        )
                        effective_state = state.accept_snapshot(target)
                    request = replace(
                        template,
                        observation_id=Identifier(
                            "sim-observation:"
                            + hashlib.sha256(
                                repr(
                                    tuple(
                                        stream
                                        for stream in state.streams
                                        if stream.market == event.market
                                    )
                                ).encode()
                            ).hexdigest()
                        ),
                        state=effective_state,
                        evaluated_at=event.at,
                        account_as_of=event.at,
                        account_reconciled=True,
                        has_conflicting_order=False,
                        decision_history=histories.get(event.market, DecisionHistory()),
                        risk_snapshot=RiskSnapshot(
                            cash - reserved,
                            tuple(
                                MarketExposure(market, value) for market, value in exposures.items()
                            ),
                        ),
                        portfolio_snapshot=PortfolioSnapshot(
                            tuple(lot.position for lot in lots),
                            equity,
                            peak_equity,
                            max(Decimal(0), starting_balance - equity),
                            template.portfolio_snapshot.kill_switch_active,
                        ),
                    )
                    decision = evaluate_financial_decision(request)
                    histories[event.market] = decision.history
                    fill = None
                    reason = decision.reason.value
                    disposition = decision.disposition.value
                    if (
                        decision.disposition is FinanceDisposition.PROPOSE
                        and decision.intent is not None
                    ):
                        intent = decision.intent
                        if intent.action.value != "buy":
                            raise BotSimulationError(
                                "Legacy settlement replay cannot simulate sales"
                            )
                        if intent.execution_style is ExecutionStyle.MAKER:
                            reason, disposition = "maker_flow_evidence_required", "wait"
                        else:
                            assert target is not None
                            side = ContractSide(intent.side.value)
                            token = hashlib.sha256(
                                intent.timing_intent.intent_id.value.encode()
                            ).hexdigest()[:24]
                            order_id = Identifier(f"sim-order-{token}")
                            if any(order.order_id == order_id for order in orders):
                                raise BotSimulationError(
                                    "Simulated intent identity was already executed"
                                )
                            order = SimulatedOrder(
                                order_id,
                                side,
                                intent.execution_style,
                                intent.limit_price,
                                intent.quantity,
                                event.market,
                                target.venue_market_id,
                                event.at,
                            )
                            fill = simulate_fill(
                                order,
                                target,
                                queue_model=queue_model,
                                now=event.at,
                                maximum_age_ms=template.edge_config.maximum_age_ms,
                            )
                            entry_fee = costs.entry_cost(fill.filled_quantity)
                            settlement_fee = costs.settlement_cost(fill.filled_quantity)
                            if fill.total_cost + entry_fee + settlement_fee > cash - reserved:
                                raise BotSimulationError(
                                    "Simulated cash and fees exceed available balance"
                                )
                            lifecycle = OrderState(order_id, intent.quantity)
                            for kind in (OrderEventKind.APPROVE_RISK, OrderEventKind.SUBMIT):
                                lifecycle = transition_order(lifecycle, OrderEvent(kind))
                            lifecycle = transition_order(
                                lifecycle,
                                OrderEvent(
                                    OrderEventKind.ACKNOWLEDGE,
                                    venue_order_id=Identifier(f"sim-venue-{token}"),
                                ),
                            )
                            if fill.filled_quantity.units:
                                assert fill.execution_price is not None
                                kind = (
                                    OrderEventKind.FILL
                                    if fill.remaining_quantity.units == 0
                                    else OrderEventKind.PARTIAL_FILL
                                )
                                lifecycle = transition_order(
                                    lifecycle,
                                    OrderEvent(
                                        kind,
                                        fill.filled_quantity,
                                        fill_id=Identifier(f"sim-fill-{token}"),
                                    ),
                                )
                                lots.append(
                                    HeldLot(
                                        PortfolioPosition(
                                            event.market,
                                            side,
                                            fill.execution_price,
                                            fill.filled_quantity,
                                            entry_fee + settlement_fee,
                                        ),
                                        target.venue_market_id,
                                        entry_fee,
                                        settlement_fee,
                                    )
                                )
                                cash -= fill.total_cost + entry_fee
                                key = (target.venue_market_id, target.event_id, side)
                                used_depth[key] = (
                                    used_depth.get(key, 0) + fill.filled_quantity.units
                                )
                            if fill.remaining_quantity.units:
                                lifecycle = transition_order(
                                    lifecycle, OrderEvent(OrderEventKind.REQUEST_CANCEL)
                                )
                                lifecycle = transition_order(
                                    lifecycle, OrderEvent(OrderEventKind.CONFIRM_CANCEL)
                                )
                            orders.append(lifecycle)
                    decisions.append(
                        SimulatedDecision(event.event_id, reason, disposition, fill, decision)
                    )

        if cash < 0:
            raise BotSimulationError("Account cash became negative")
        aggregates: dict[tuple[Identifier, MarketKey, ContractSide], tuple[Decimal, Decimal]] = {}
        for lot in lots:
            position_key = (lot.venue_market_id, lot.position.market, lot.position.side)
            qty, cost = aggregates.get(position_key, (Decimal(0), Decimal(0)))
            aggregates[position_key] = (
                qty + Decimal(lot.position.quantity.units),
                cost + lot.position.cost,
            )
        positions = tuple(
            PositionRecord(
                venue_id,
                Identifier(market.stable_key().replace("|", ":")),
                side,
                Decimal(qty),
                cost,
            )
            for (venue_id, market, side), (qty, cost) in aggregates.items()
        )
        snapshots.append(
            (event.event_id, AccountSnapshot(event.at, cash, positions, tuple(orders)))
        )
        marked = _marked_equity(state, lots, cash, event.at, policies, used_depth)
        if marked is None:
            unavailable_equity_marks += 1
            _break_persistence(histories)
        else:
            peak_equity = max(peak_equity, marked)
            maximum_drawdown = max(maximum_drawdown, peak_equity - marked)
    return BotReplayResult(
        _configuration_hash(templates, costs, starting_balance, queue_model),
        hashlib.sha256(
            json.dumps(
                [asdict(event) for event in events],
                sort_keys=True,
                separators=(",", ":"),
                default=_json,
            ).encode()
        ).hexdigest(),
        tuple(decisions),
        tuple(snapshots),
        duplicates,
        cash,
        cash - starting_balance if not lots else None,
        maximum_drawdown,
        unavailable_equity_marks=unavailable_equity_marks,
    )


def persist_bot_replay(result: BotReplayResult, store: SQLiteStateStore) -> None:
    """Replaying a committed prefix after restart preserves idempotent account evidence."""
    for event_id, snapshot in result.snapshots:
        token = hashlib.sha256(event_id.value.encode()).hexdigest()
        store.append(f"{result.config_hash[:24]}:{token}", snapshot)
