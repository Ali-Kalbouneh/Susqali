from dataclasses import replace
from decimal import Context, Decimal, Inexact, localcontext
from itertools import product
from pathlib import Path

import pytest

from susqali.domain.values import Identifier, Party, Price, Quantity, Venue, fill_quantity
from susqali.execution.account_finance import (
    AccountFinanceError,
    bind_account_financial_inputs,
    house_stress_outcomes,
)
from susqali.execution.canary_plan import prepare_first_canary
from susqali.execution.orders import OrderEvent, OrderEventKind
from susqali.execution.state_store import PositionRecord
from susqali.finance.decision import evaluate_financial_decision
from susqali.finance.recording import RuntimeEvaluation, decode_evaluation, encode_evaluation
from susqali.risk.portfolio import (
    ContractSide,
    JointOutcome,
    PortfolioPosition,
    PortfolioSnapshot,
    assess_portfolio,
)
from tests.integration.test_first_canary_plan import setup
from tests.unit.test_financial_decision import MARKET, NOW


def test_exact_fractional_account_binding_and_private_decision_roundtrip(tmp_path: Path) -> None:
    store, o = setup(tmp_path / "account.sqlite3")
    position = PositionRecord(
        Identifier("36"),
        Identifier("318"),
        ContractSide.YES,
        Decimal("1.095"),
        Decimal("0.49999999"),
    )
    account = replace(
        o["account"],
        snapshot=replace(
            o["account"].snapshot,
            balance=Decimal(100000) - position.cost_basis,
            positions=(position,),
        ),
    )
    with localcontext(Context(prec=2, traps=[Inexact])):
        inputs = bind_account_financial_inputs(
            o["inputs"],
            account,
            store.all(),
            o["policy"],
            {Identifier("36"): (Identifier("318"), MARKET)},
            at=NOW,
        )
        holding = inputs.portfolio_snapshot.positions[0]
        assert holding.quantity.units == Decimal("1.095")
        assert holding.cost == position.cost_basis
        assert inputs.risk_snapshot.contract_exposures[0].worst_case_loss == position.cost_basis
        # Unavailable depth is marked conservatively, never at cost or fair value.
        assert inputs.portfolio_snapshot.equity < Decimal(100000)
        assert inputs.portfolio_snapshot.peak_equity >= Decimal(100000)
        assert inputs.portfolio_snapshot.session_loss > 0
    decision = evaluate_financial_decision(inputs)
    record = RuntimeEvaluation(
        inputs, decision, account.revision, o["policy"].configuration_hash, "b" * 64, "c" * 64
    )
    assert (
        decode_evaluation(encode_evaluation(record, code_revision="a" * 40), code_revision="a" * 40)
        == record
    )


@pytest.mark.parametrize("broken", ["unmapped", "identity", "stale", "disconnected", "missing"])
def test_position_evidence_failure_never_flattens_portfolio(tmp_path: Path, broken: str) -> None:
    store, o = setup(tmp_path / "account.sqlite3")
    p = PositionRecord(
        Identifier("36"), Identifier("318"), ContractSide.YES, Decimal(1), Decimal("0.4")
    )
    account = replace(o["account"], snapshot=replace(o["account"].snapshot, positions=(p,)))
    bindings = {Identifier("36"): (Identifier("318"), MARKET)}
    inputs = o["inputs"]
    if broken == "unmapped":
        bindings = {}
    if broken == "identity":
        bindings[Identifier("36")] = (Identifier("999"), MARKET)
    if broken in ("stale", "disconnected", "missing"):
        from datetime import timedelta

        state = replace(
            inputs.state,
            streams=tuple(
                replace(s, synchronized=False)
                if broken == "disconnected"
                else replace(s, quote=None)
                if broken == "missing"
                else replace(s, quote=replace(s.quote, event_timestamp=NOW - timedelta(seconds=6)))
                if s.quote
                else s
                for s in inputs.state.streams
                if s.key.venue is Venue.SUSQ
            ),
        )
        inputs = replace(inputs, state=state)
    with pytest.raises(AccountFinanceError):
        bind_account_financial_inputs(inputs, account, store.all(), o["policy"], bindings, at=NOW)


def test_house_loss_extrema_equal_complete_joint_enumeration(tmp_path: Path) -> None:
    _, o = setup(tmp_path / "account.sqlite3")
    markets = tuple(
        replace(MARKET, district=d, party=p)
        for d in ("02", "03", "04")
        for p in (Party.DEMOCRATIC, Party.REPUBLICAN)
    )
    holdings = tuple(
        PortfolioPosition(
            m,
            ContractSide.YES if i % 3 else ContractSide.NO,
            Price.from_string("0.4"),
            fill_quantity(Decimal("2.5")),
        )
        for i, m in enumerate(markets)
    )
    candidate = markets[2]
    compressed = house_stress_outcomes(holdings, candidate)
    full = tuple(
        JointOutcome(
            Identifier(f"full:{i}"),
            frozenset(m for m in markets if m.party is outcomes[int(m.district or "0") - 2]),
        )
        for i, outcomes in enumerate(
            product((Party.DEMOCRATIC, Party.REPUBLICAN, Party.INDEPENDENT), repeat=3)
        )
    )
    snapshot = PortfolioSnapshot(holdings, Decimal(100000), Decimal(100000), Decimal(0))
    assert len(compressed) <= 3
    for side in ContractSide:
        added = PortfolioPosition(candidate, side, Price.from_string("0.5"), Quantity(1))

        def loss(
            scenarios: tuple[JointOutcome, ...], proposed: PortfolioPosition = added
        ) -> Decimal | None:
            return assess_portfolio(
                snapshot,
                (),
                o["inputs"].portfolio_limits,
                scenarios,
                outcome_space_verified=True,
                proposed_position=proposed,
            ).worst_case_loss

        assert loss(compressed) == loss(full)


def test_tiny_executed_holding_retains_exact_cash_risk(tmp_path: Path) -> None:
    store, o = setup(tmp_path / "account.sqlite3")
    with localcontext(Context(prec=80)):
        p = PositionRecord(
            Identifier("36"),
            Identifier("318"),
            ContractSide.YES,
            Decimal("0.000000000000000001"),
            Decimal("0.000000000000000000005"),
        )
        a = replace(
            o["account"],
            snapshot=replace(
                o["account"].snapshot, balance=Decimal(100000) - p.cost_basis, positions=(p,)
            ),
        )
    bound = bind_account_financial_inputs(
        o["inputs"],
        a,
        store.all(),
        o["policy"],
        {Identifier("36"): (Identifier("318"), MARKET)},
        at=NOW,
    )
    assert bound.portfolio_snapshot.positions[0].cost == p.cost_basis
    assert bound.risk_snapshot.free_balance == a.snapshot.balance


@pytest.mark.parametrize(
    "fault",
    [
        "stale_account",
        "orders_changed",
        "open_order",
        "unmapped_hold",
        "over_reserved",
        "unsupported",
    ],
)
def test_unverified_account_or_unusable_reservations_cannot_create_financial_inputs(
    tmp_path: Path, fault: str
) -> None:
    from datetime import timedelta

    from susqali.domain.values import Office

    store, o = setup(tmp_path / "account.sqlite3")
    account = o["account"]
    inputs = o["inputs"]
    bindings = {Identifier("36"): (Identifier("318"), MARKET)}
    if fault == "stale_account":
        account = replace(
            account, snapshot=replace(account.snapshot, captured_at=NOW - timedelta(seconds=6))
        )
    elif fault == "unsupported":
        inputs = replace(inputs, market=replace(MARKET, office=Office.SENATE, district=None))
    else:
        saved = prepare_first_canary(store, **o).reserved
        if fault != "open_order":
            saved = store.event(
                saved.state.order_id,
                Identifier("reject"),
                OrderEvent(OrderEventKind.REJECT),
                at=NOW,
                expected_revision=saved.revision,
            )
        if fault != "orders_changed":
            account = replace(account, snapshot=replace(account.snapshot, orders=(saved.state,)))
        if fault == "unmapped_hold":
            bindings = {}
        if fault == "over_reserved":
            account = replace(account, snapshot=replace(account.snapshot, balance=Decimal(0)))
    with pytest.raises(AccountFinanceError):
        bind_account_financial_inputs(inputs, account, store.all(), o["policy"], bindings, at=NOW)


def test_no_holding_marks_only_visible_executable_depth(tmp_path: Path) -> None:
    store, o = setup(tmp_path / "account.sqlite3")
    position = PositionRecord(
        Identifier("36"), Identifier("318"), ContractSide.NO, Decimal("1.5"), Decimal(".8")
    )
    account = replace(
        o["account"],
        snapshot=replace(o["account"].snapshot, balance=Decimal("99999.2"), positions=(position,)),
    )
    from susqali.domain.market_state import CanonicalMarketState

    state = CanonicalMarketState()
    for s in o["inputs"].state.streams:
        assert s.quote is not None
        state = state.accept_snapshot(
            replace(s.quote, ask_size=Decimal(".25")) if s.key.venue is Venue.SUSQ else s.quote
        )
    inputs = bind_account_financial_inputs(
        replace(o["inputs"], state=state),
        account,
        store.all(),
        o["policy"],
        {Identifier("36"): (Identifier("318"), MARKET)},
        at=NOW,
    )
    assert inputs.portfolio_snapshot.equity == Decimal("99999.325")
    assert inputs.portfolio_snapshot.positions[0].cost == Decimal(".8")
