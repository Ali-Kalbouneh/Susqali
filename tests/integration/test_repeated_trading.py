import asyncio
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.account import ReadFill, ReadOrder
from susqali.app.canary_runtime import run_first_canary_session
from susqali.app.canary_startup import CanaryStartupCheck
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Price, Quantity, Venue
from susqali.execution.canary_plan import prepare_first_canary
from susqali.execution.dispatch import SubmissionResponse
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.purchase_ledger import reconstruct_purchases
from susqali.execution.recovery import recover_known_order
from susqali.execution.state_store import SQLiteStateStore
from susqali.storage.source import exact_json
from tests.contract.test_susq_order_reads import detail, page
from tests.contract.test_susq_receipts import response
from tests.integration.test_canary_runtime import fixture
from tests.integration.test_first_canary_gate import allow
from tests.integration.test_first_canary_plan import setup
from tests.unit.test_financial_decision import MARKET
from tests.unit.test_purchase_ledger import TID, seed, trade


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("round_trip", [False, True])
def test_confirmed_fills_allow_following_orders_with_retained_positions_and_fees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool, round_trip: bool
) -> None:
    path = tmp_path / "session.sqlite3"
    options, timer, records = fixture(path, monkeypatch, new_quotes=True)
    venue: dict[int, tuple[Any, Any]] = {}
    factory = options["candidate_factory"]
    original_state = options["read_state"]

    def read_state() -> CanonicalMarketState:
        current = original_state()
        assert isinstance(current, CanonicalMarketState)
        if not round_trip or len(venue) != 1:
            return current
        return CanonicalMarketState(
            tuple(
                replace(
                    s,
                    quote=replace(
                        s.quote,
                        best_bid=Price.from_string("0.85" if s.key.venue is Venue.SUSQ else "0.1"),
                        best_ask=Price.from_string("0.90" if s.key.venue is Venue.SUSQ else "0.2"),
                    ),
                )
                if s.quote is not None
                else s
                for s in current.streams
            )
        )

    options["read_state"] = read_state

    def one_share(account: Any, at: Any) -> Any:
        candidate = factory(account, at)
        return replace(
            candidate,
            inputs=replace(
                candidate.inputs,
                requested_quantity=Quantity(1),
                edge_config=replace(candidate.inputs.edge_config, per_contract_cost=Decimal(".10")),
            ),
        )

    options["candidate_factory"] = one_share

    class ScopedReads:
        def get_order(
            self, order_id: int, *, fills: bool = False, cursor: str | None = None
        ) -> PublicResponse:
            cmd, at = venue[order_id]
            assert cmd.limit_price is not None
            if fills:
                row = page()
                row.update(
                    orderId=order_id,
                    tournamentId=TID,
                    totalQuantityFilled=1,
                    avgFillPrice=cmd.limit_price.decimal(),
                )
                row["data"][0].update(
                    id=order_id,
                    quantity=1,
                    price=cmd.limit_price.decimal(),
                    filledAt=at.isoformat(),
                )
            else:
                row = detail()
                row.update(
                    id=order_id,
                    tournamentId=TID,
                    open=False,
                    quantity=1,
                    priceLimit=cmd.limit_price.decimal(),
                    createdAt=at.isoformat(),
                    expirationDate=cmd.expiration_at.isoformat(),
                    action=cmd.action.value,
                )
            return PublicResponse(200, exact_json(row).encode())

    def startup(
        reader: Any, database: Path, *, clock: Any, allow_sales: bool = False
    ) -> CanaryStartupCheck:
        store = SQLiteIntentStore(database)
        for saved in store.all():
            if saved.state.status is OrderStatus.UNKNOWN:
                recovered = recover_known_order(
                    store,
                    ScopedReads(),
                    saved.state.order_id,
                    Identifier("recovery:" + str(timer.ticks)),
                    clock=clock,
                )
                assert recovered.intent.state.status is OrderStatus.FILLED, recovered.reason
        orders = []
        fills = []
        entries = [replace(seed(), amount=Decimal(100000))]
        for identity, (cmd, at) in venue.items():
            price = cmd.limit_price.decimal()
            orders.append(
                ReadOrder(
                    identity,
                    cmd.exchange_id,
                    "yes",
                    cmd.action.value,
                    Decimal(1),
                    price,
                    False,
                    at,
                    cmd.expiration_at,
                    TID,
                )
            )
            fills.append(
                ReadFill(
                    identity,
                    identity,
                    cmd.exchange_id,
                    Identifier("318"),
                    price,
                    Decimal(1),
                    "yes",
                    at,
                )
            )
            entries.append(
                replace(
                    trade(),
                    event_id=f"trade:{identity}",
                    at=at,
                    quantity=Decimal(1),
                    price=price,
                    order_type=cmd.action.value.upper(),
                    transaction_type="TRADE_" + cmd.action.value.upper(),
                )
            )
        ledger = reconstruct_purchases(
            tuple(entries),
            tuple(orders),
            tuple(fills),
            tournament_id=TID,
            observed_at=clock(),
            allow_sales=True,
        )
        account = SQLiteStateStore(database).append_with_economic_history(
            "account:" + str(timer.ticks),
            replace(ledger.snapshot(clock()), orders=tuple(s.state for s in store.all())),
            tuple(entries),
            tournament_id=TID,
            proof_scope="linked_cash_trades",
        )
        return CanaryStartupCheck(
            "linked_budget_verified_other_live_gates_required",
            True,
            0,
            account,
            ledger.initial_balance,
            ledger.peak_equity_bound,
        )

    monkeypatch.setattr("susqali.app.canary_runtime.check_canary_startup", startup)

    def transport(plan: Any, gate: Any) -> Any:
        def send(request: Any) -> SubmissionResponse:
            saved = SQLiteIntentStore(path).latest(plan.reserved.state.order_id)
            assert saved is not None
            gate(saved, timer.clock())
            cmd = saved.command
            assert cmd.limit_price is not None
            price = cmd.limit_price.decimal()
            identity = len(venue) + 1
            venue[identity] = cmd, timer.clock()
            return SubmissionResponse(
                200,
                exact_json(
                    response(
                        orderId=identity,
                        price=price,
                        quantity=1,
                        remainingQuantity=0,
                        quantityTraded=1,
                        totalCost=price,
                        fillPrice=price,
                        open=False,
                        action=cmd.action.value,
                    )
                ).encode(),
            )

        return send

    options.update(
        submission_enabled=True,
        authority_gate=allow,
        send_factory=transport,
        market_bindings={Identifier("36"): (Identifier("318"), MARKET)},
        maximum_attempts=2,
        maximum_cycles=3,
    )
    if restart:
        first = asyncio.run(run_first_canary_session(**dict(options, maximum_cycles=1)))
        assert first.attempts == 1
        timer.ticks += 1
    result = asyncio.run(run_first_canary_session(**options))
    assert result.reason != "session_error_requires_recovery"
    assert result.attempts == 2
    assert len(venue) == (3 if restart else 2)
    assert records[1].inputs.portfolio_snapshot.positions[0].quantity.units == 1
    assert records[1].inputs.risk_snapshot.free_balance == Decimal(100000) - venue[1][
        0
    ].limit_price.decimal() - Decimal(".10")
    assert len({s.command.idempotency_key for s in SQLiteIntentStore(path).all()}) == len(venue)
    assert all(s.state.status is OrderStatus.FILLED for s in SQLiteIntentStore(path).all())
    if round_trip:
        assert [cmd.action.value for cmd, _ in venue.values()] == (
            ["buy", "sell", "buy"] if restart else ["buy", "sell"]
        )
        assert records[1].decision.intent is not None
        assert records[1].decision.intent.action.value == "sell"


def test_repeated_mode_never_replaces_unknown_order_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "unknown.sqlite3"
    options, _, records = fixture(path, monkeypatch, new_quotes=True)
    options.update(
        market_bindings={Identifier("36"): (Identifier("318"), MARKET)}, maximum_attempts=3
    )
    sends = 0

    def transport(plan: Any, gate: Any) -> Any:
        def send(request: Any) -> SubmissionResponse:
            nonlocal sends
            sends += 1
            raise TimeoutError()

        return send

    options.update(submission_enabled=True, authority_gate=allow, send_factory=transport)
    first = asyncio.run(run_first_canary_session(**options))
    second = asyncio.run(run_first_canary_session(**options))
    assert first.attempts == sends == 1 and second.attempts == 0
    assert len(records) == 1
    saved = SQLiteIntentStore(path).all()[0]
    assert saved.state.status is OrderStatus.UNKNOWN and saved.cash_admission is not None


def test_known_open_order_is_managed_before_fresh_proof_allows_next_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "open.sqlite3"
    options, timer, records = fixture(path, monkeypatch, new_quotes=True)
    store, kwargs = setup(tmp_path / "template.sqlite3")
    # Reserve against the session's retained proof, then model an acknowledged order.
    store = SQLiteIntentStore(path)
    kwargs["account"] = SQLiteStateStore(path).latest()
    saved = prepare_first_canary(store, **kwargs).reserved
    for event in (
        OrderEvent(OrderEventKind.SUBMIT),
        OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
    ):
        saved = store.event(
            saved.state.order_id,
            Identifier(f"event:{saved.revision}"),
            event,
            at=timer.clock(),
            expected_revision=saved.revision,
        )
    calls = []
    timer.ticks = 1

    def startup(
        reader: Any, database: Path, *, clock: Any, allow_sales: bool = False
    ) -> CanaryStartupCheck:
        account = SQLiteStateStore(database).append_with_economic_history(
            f"tick:{timer.ticks}",
            replace(
                kwargs["account"].snapshot,
                captured_at=clock(),
                orders=tuple(i.state for i in store.all()),
            ),
            (replace(seed(), amount=Decimal(100000)),),
            tournament_id=TID,
            proof_scope="linked_one_side_purchase_budget",
        )
        return CanaryStartupCheck("linked", True, 0, account)

    def manage(journal: Any, at: Any) -> None:
        assert not records
        calls.append(at)
        current = journal[0]
        for event in (
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
            OrderEvent(OrderEventKind.CONFIRM_CANCEL),
        ):
            current = store.event(
                current.state.order_id,
                Identifier(f"cancel:{current.revision}"),
                event,
                at=at,
                expected_revision=current.revision,
            )

    monkeypatch.setattr("susqali.app.canary_runtime.check_canary_startup", startup)
    options.update(
        market_bindings={Identifier("36"): (Identifier("318"), MARKET)},
        maximum_attempts=2,
        manage_open_orders=manage,
        maximum_cycles=2,
    )
    result = asyncio.run(run_first_canary_session(**options))
    assert len(calls) == 1 and result.evaluations == 1 and result.attempts == 0
    assert records[0].account_revision > saved.provenance.account_revision
    assert store.all()[0].state.status is OrderStatus.CANCELLED
