"""Bind verified BUY-account holdings to the existing financial risk engine."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Context, Decimal, localcontext

from susqali.domain.values import (
    Identifier,
    MarketKey,
    Office,
    Party,
    Price,
    Venue,
    fill_quantity,
    utc,
)
from susqali.execution.cash_admission import cash_hold
from susqali.execution.intent_store import DurableIntent
from susqali.execution.orders import OrderStatus
from susqali.execution.state_store import StoredSnapshot
from susqali.finance.decision import FinancialDecisionRequest
from susqali.operations.canary_config import CanaryPolicy
from susqali.risk.engine import MarketExposure, RiskLimits, RiskSnapshot
from susqali.risk.portfolio import (
    ContractSide,
    GroupKind,
    GroupMembership,
    JointOutcome,
    PortfolioPosition,
    PortfolioSnapshot,
)

type MarketBindings = Mapping[Identifier, tuple[Identifier, MarketKey]]


class AccountFinanceError(ValueError):
    pass


def _race(market: MarketKey) -> tuple[str, str, str, str]:
    if (
        market.office is not Office.HOUSE
        or market.party not in (Party.DEMOCRATIC, Party.REPUBLICAN)
        or market.variant != "party_winner"
    ):
        raise AccountFinanceError("account_finance_outcome_scope_unsupported")
    return (
        market.election_date.isoformat(),
        market.office.value,
        market.jurisdiction,
        market.district or "",
    )


def house_stress_outcomes(
    positions: tuple[PortfolioPosition, ...],
    candidate: MarketKey,
) -> tuple[JointOutcome, ...]:
    """Exact loss extrema without a cross-product of unrelated House races.

    Each race includes Democratic, Republican and neither-party outcomes. For
    other races select their lowest payout; enumerate all candidate-race outcomes.
    Every omitted combination has at least the same payout, for either new side.
    """
    groups: dict[tuple[str, str, str, str], set[MarketKey]] = {}
    for market in {candidate, *(p.market for p in positions)}:
        groups.setdefault(_race(market), set()).add(market)
    alternatives: dict[tuple[str, str, str, str], tuple[frozenset[MarketKey], ...]] = {
        race: tuple(
            frozenset(m for m in markets if m.party is party)
            for party in (Party.DEMOCRATIC, Party.REPUBLICAN, Party.INDEPENDENT)
        )
        for race, markets in groups.items()
    }
    with localcontext(Context(prec=80)):
        base: set[MarketKey] = set()
        for race, variants in sorted(alternatives.items()):
            if race == _race(candidate):
                continue

            def payout(
                yes: frozenset[MarketKey], current_race: tuple[str, str, str, str] = race
            ) -> Decimal:
                return sum(
                    (
                        Decimal(p.quantity.units)
                        for p in positions
                        if _race(p.market) == current_race
                        and ((p.market in yes) == (p.side is ContractSide.YES))
                    ),
                    Decimal(0),
                )

            worst = min(variants, key=payout)
            base.update(worst)
    states = {frozenset(base) | yes for yes in alternatives[_race(candidate)]}
    ordered = sorted(states, key=lambda yes: tuple(sorted(m.stable_key() for m in yes)))
    return tuple(
        JointOutcome(Identifier(f"account:scenario:{i}"), yes) for i, yes in enumerate(ordered)
    )


def bind_account_financial_inputs(
    inputs: FinancialDecisionRequest,
    account: StoredSnapshot,
    intents: tuple[DurableIntent, ...],
    policy: CanaryPolicy,
    bindings: MarketBindings,
    *,
    at: datetime,
    initial_balance: Decimal | None = None,
    peak_equity_bound: Decimal | None = None,
) -> FinancialDecisionRequest:
    """Use actual cash, exact costs and conservative executable liquidation marks.

    Only terminal/abandoned orders permit a new decision with the one-open-order
    policy. The linked BUY-only ledger excludes sales, netting and settlement.
    Cash plus full contractual payouts is therefore a conservative upper bound
    on historical equity peaks; it cannot conceal drawdown after a restart.
    """
    at = utc(at)
    if any(
        value is not None and (not isinstance(value, Decimal) or not value.is_finite() or value < 0)
        for value in (initial_balance, peak_equity_bound)
    ):
        raise AccountFinanceError("account_finance_history_bounds_invalid")
    if not timedelta(0) <= at - account.snapshot.captured_at <= timedelta(
        seconds=5
    ) or account.snapshot.orders != tuple(i.state for i in intents):
        raise AccountFinanceError("account_finance_proof_stale_or_changed")
    if any(
        not i.unsent_abandonment_verified
        and i.state.status
        not in (
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.EXPIRED,
            OrderStatus.REJECTED,
        )
        for i in intents
    ):
        raise AccountFinanceError("account_finance_order_requires_monitoring")
    positions: list[PortfolioPosition] = []
    exposure: dict[MarketKey, Decimal] = {}
    with localcontext(Context(prec=80)):
        held = Decimal(0)
        for intent in intents:
            amount = cash_hold(intent)
            if amount == 0:
                continue
            binding = bindings.get(intent.command.exchange_id)
            if binding is None:
                raise AccountFinanceError("account_finance_reservation_unmapped")
            held += amount
            exposure[binding[1]] = exposure.get(binding[1], Decimal(0)) + amount
        available = account.snapshot.balance - held
        if available < 0:
            raise AccountFinanceError("account_finance_cash_over_reserved")
        liquidation = basis = quantity = Decimal(0)
        for position in account.snapshot.positions:
            binding = bindings.get(position.exchange_id)
            if binding is None or binding[0] != position.market_id or position.quantity <= 0:
                raise AccountFinanceError("account_finance_position_unmapped")
            market = binding[1]
            _race(market)
            streams = tuple(
                s for s in inputs.state.streams if s.market == market and s.key.venue is Venue.SUSQ
            )
            if (
                len(streams) != 1
                or not streams[0].synchronized
                or streams[0].quote is None
                or streams[0].key.venue_market_id != position.exchange_id
                or not streams[0].quote.is_fresh(at, inputs.edge_config.maximum_age_ms)
            ):
                raise AccountFinanceError("account_finance_position_mark_unavailable")
            quote = streams[0].quote
            price = (
                quote.best_bid
                if position.side is ContractSide.YES
                else (quote.best_ask.complement() if quote.best_ask is not None else None)
            )
            depth = quote.bid_size if position.side is ContractSide.YES else quote.ask_size
            liquidation += (
                price.decimal() * min(position.quantity, depth) if price is not None else Decimal(0)
            )
            entry = (position.cost_basis / position.quantity).quantize(
                Decimal("0.000001"), rounding=ROUND_FLOOR
            )
            entry_price = Price.from_string(format(entry, "f"))
            remainder = position.cost_basis - entry_price.decimal() * position.quantity
            positions.append(
                PortfolioPosition(
                    market, position.side, entry_price, fill_quantity(position.quantity), remainder
                )
            )
            basis += position.cost_basis
            quantity += position.quantity
            exposure[market] = exposure.get(market, Decimal(0)) + position.cost_basis
        equity = available + liquidation
        initial_equity = (
            initial_balance
            if initial_balance is not None
            else max(
                account.snapshot.balance + basis,
                inputs.portfolio_snapshot.equity + inputs.portfolio_snapshot.session_loss
                if policy.cash.allow_sales
                else Decimal(0),
            )
        )
        historical_peak = (
            peak_equity_bound
            if peak_equity_bound is not None
            else (inputs.portfolio_snapshot.peak_equity if policy.cash.allow_sales else Decimal(0))
        )
        peak_bound = max(
            initial_equity, account.snapshot.balance + quantity, equity, historical_peak
        )
        session_loss = max(Decimal(0), initial_equity - equity)
    markets = {inputs.market, *(p.market for p in positions)}
    memberships = set(inputs.portfolio_memberships)
    caps = {(kind, identity): cap for kind, identity, cap in inputs.portfolio_limits.group_caps}
    for market in markets:
        groups = (
            (GroupKind.RACE, "race:" + ":".join(_race(market))),
            (GroupKind.STATE, "state:" + market.jurisdiction),
            (GroupKind.CHAMBER, "chamber:house"),
            (GroupKind.PARTY, "party:" + market.party.value),
        )
        for kind, name in groups:
            identity = Identifier(name)
            memberships.add(GroupMembership(market, kind, identity))
            caps[kind, identity] = min(
                caps.get((kind, identity), policy.cash.maximum_gross_exposure),
                policy.cash.maximum_gross_exposure,
            )
    return replace(
        inputs,
        evaluated_at=at,
        account_as_of=account.snapshot.captured_at,
        account_reconciled=True,
        risk_snapshot=RiskSnapshot(
            available,
            tuple(
                MarketExposure(m, v)
                for m, v in sorted(exposure.items(), key=lambda p: p[0].stable_key())
            ),
        ),
        risk_limits=RiskLimits(
            min(inputs.risk_limits.maximum_order_notional, policy.cash.maximum_order_notional),
            min(inputs.risk_limits.maximum_contract_notional, policy.cash.maximum_gross_exposure),
            max(inputs.risk_limits.minimum_free_balance, policy.cash.minimum_cash),
        ),
        portfolio_snapshot=PortfolioSnapshot(
            tuple(positions),
            equity,
            peak_bound,
            session_loss,
            inputs.portfolio_snapshot.kill_switch_active,
        ),
        portfolio_memberships=tuple(
            sorted(
                memberships, key=lambda m: (m.market.stable_key(), m.kind.value, m.group_id.value)
            )
        ),
        portfolio_limits=replace(
            inputs.portfolio_limits,
            group_caps=tuple(
                (kind, identity, cap)
                for (kind, identity), cap in sorted(
                    caps.items(), key=lambda p: (p[0][0].value, p[0][1].value)
                )
            ),
        ),
        joint_outcomes=house_stress_outcomes(tuple(positions), inputs.market),
        outcome_space_verified=True,
        allow_position_exits=policy.cash.allow_sales,
    )
