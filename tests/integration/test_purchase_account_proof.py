import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.adapters.susq.readonly import SusqContractError
from susqali.app.account_probe import probe_account
from susqali.app.cli import main
from susqali.domain.values import Identifier, Quantity
from susqali.execution.orders import OrderState, OrderStatus
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore, StateStoreError
from susqali.storage.source import exact_json
from tests.contract.test_susq_account import NOW, cash, fill, order, page
from tests.contract.test_susq_economic import transaction
from tests.integration.test_seed_account_reconciliation import Opening


def fixture_numbers(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {key: fixture_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [fixture_numbers(item) for item in value]
    return value


class Purchases(Opening):
    def __init__(self, fault: str = "") -> None:
        super().__init__()
        self.proof_fault = fault
        self.position_reads = 0

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        data: dict[str, Any]
        if endpoint is TournamentEndpoint.INFO:
            data = cash()
            data["myBalance"] = Decimal("99998.74")
            if self.proof_fault == "cash":
                data["myBalance"] = Decimal("99998.75")
        elif endpoint is TournamentEndpoint.POSITIONS:
            self.position_reads += 1
            position = {
                "exchangeId": "36",
                "marketId": "318",
                "marketTitle": "private-display-fixture",
                "option": "YES",
                "settled": False,
                "quantity": 3,
                "avgCost": Decimal(".42"),
                "currentPrice": Decimal(".42"),
                "marketValue": Decimal("1.26"),
                "costBasis": Decimal("1.26"),
                "unrealizedPnl": 0,
                "unrealizedPnlPct": 0,
                "moneyEarned": 0,
                "lots": [],
            }
            if self.proof_fault == "position":
                position["quantity"] = 4
            if self.proof_fault == "basis":
                position["costBasis"] = Decimal("1.27")
            if self.proof_fault == "settled":
                position["settled"] = True
            if self.proof_fault == "changed" and self.position_reads > 1:
                position["quantity"] = 4
            data = {
                "positions": [position],
                "summary": {
                    "totalMarketValue": Decimal("1.26"),
                    "totalCostBasis": Decimal("1.26"),
                    "totalUnrealizedPnl": 0,
                },
            }
            if self.proof_fault == "summary":
                data["summary"]["totalCostBasis"] = Decimal("1.27")
        elif endpoint is TournamentEndpoint.ORDERS:
            row = order()
            row.update(id=1, exchangeId="36", quantity=10, open=False, side="yes", action="buy")
            if self.proof_fault == "open":
                row["open"] = True
            data = page([row])
        elif endpoint is TournamentEndpoint.FILLS:
            row = fill()
            row.update(
                id=1,
                orderId=1,
                exchangeId="36",
                marketId="318",
                price=Decimal(".42"),
                quantity=3,
                side="yes",
                filledAt=NOW,
            )
            data = page([row])
        elif endpoint is TournamentEndpoint.TRANSACTIONS:
            opening = transaction()
            opening.update(
                event_id="opening",
                event_type="deposit",
                transactionType="OPENING_BALANCE",
                amount=100000,
            )
            trade = transaction()
            trade.update(
                event_id="purchase",
                event_type="trade",
                quantity=3,
                price=Decimal(".42"),
                amount=None,
                orderType="BUY",
                transactionType="TRADE_BUY",
                exchangeId="36",
                marketId="318",
            )
            if self.proof_fault == "sell":
                trade["orderType"] = "SELL"
            data = {
                "data": [trade, opening],
                "pagination": {"limit": 200, "hasMore": False, "nextCursor": None},
                "coverage": {"complete": True},
            }
        else:
            return super().get(
                endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor
            )
        # Existing shared fixtures use JSON number literals. Convert their wire
        # representation to Decimal before passing through the exact serializer.
        normalized = fixture_numbers(data)
        return PublicResponse(200, exact_json(normalized).encode())


def test_rest_no_fill_keeps_side_relative_purchase_cost_after_normalization(
    tmp_path: Path,
) -> None:
    class NoPurchases(Purchases):
        def get(self, endpoint: TournamentEndpoint, *args: Any, **kwargs: Any) -> PublicResponse:
            response = super().get(endpoint, *args, **kwargs)
            data = json.loads(response.body, parse_float=Decimal)
            if endpoint is TournamentEndpoint.POSITIONS:
                data["positions"][0]["quantity"] = -3
            elif endpoint in (TournamentEndpoint.ORDERS, TournamentEndpoint.FILLS):
                data["data"][0]["side"] = "no"
                if endpoint is TournamentEndpoint.FILLS:
                    data["data"][0]["quantity"] = -3
            elif endpoint is TournamentEndpoint.TRANSACTIONS:
                data["data"][0]["quantity"] = -3
            return PublicResponse(200, exact_json(data).encode())

    store = SQLiteStateStore(tmp_path / "no-purchase.sqlite3")
    result = probe_account(NoPurchases(), economic=True, purchase_store=store)
    assert result["purchase_ledger_persisted"] is True
    saved = store.latest()
    assert saved is not None and saved.snapshot.balance == Decimal("99998.74")
    assert saved.snapshot.positions[0].side.value == "no"
    assert saved.snapshot.positions[0].cost_basis == Decimal("1.26")


def test_purchase_cash_and_positions_match_and_recover_without_account_authority(
    tmp_path: Path,
) -> None:
    path = tmp_path / "private" / "purchases.sqlite3"
    result = probe_account(
        Purchases(), economic=True, parallel=True, purchase_store=SQLiteStateStore(path)
    )
    assert result["purchase_ledger_verified"] and result["purchase_ledger_persisted"]
    assert result["stable_bracketed_reads"] and result["checks"]["cash_matches_seed"] is False  # type: ignore[index]
    assert result["account_reconciled"] is False and result["order_submission_available"] is False
    saved = SQLiteStateStore(path).latest()
    assert saved is not None and saved.snapshot.balance == Decimal("99998.74")
    assert saved.snapshot.positions[0].quantity == Decimal(3) and saved.snapshot.positions[
        0
    ].cost_basis == Decimal("1.26")
    assert path.stat().st_mode & 0o777 == 0o600
    assert "private-display-fixture" not in json.dumps(result) and "99998.74" not in json.dumps(
        result
    )
    assert b"private-display-fixture" not in path.read_bytes()
    repeated = probe_account(Purchases(), economic=True, purchase_store=SQLiteStateStore(path))
    assert repeated["purchase_state_revision"] == 2


@pytest.mark.parametrize(
    "fault", ["cash", "position", "basis", "summary", "settled", "changed", "open", "sell"]
)
def test_purchase_mismatch_cannot_persist_or_grant_authority(tmp_path: Path, fault: str) -> None:
    store = SQLiteStateStore(tmp_path / "purchases.sqlite3")
    result = probe_account(Purchases(fault), economic=True, purchase_store=store)
    assert (
        result["purchase_ledger_verified"] is False and result["purchase_ledger_persisted"] is False
    )
    assert result["account_reconciled"] is False and store.latest() is None


def test_pending_local_order_state_cannot_be_erased_by_purchase_snapshot(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    store = SQLiteStateStore(tmp_path / "purchases.sqlite3")
    prior = store.append(
        "pending",
        AccountSnapshot(
            datetime(2026, 9, 30, tzinfo=UTC),
            Decimal(100000),
            (),
            (OrderState(Identifier("pending"), Quantity(3), OrderStatus.UNKNOWN),),
        ),
    )
    result = probe_account(Purchases(), economic=True, purchase_store=store)
    assert not result["purchase_ledger_persisted"] and store.latest() == prior


@pytest.mark.parametrize(
    "args",
    [
        ["--verify-purchases"],
        ["--verify-purchases", "--economic"],
        ["--verify-purchases", "--reconcile-initial", "--economic", "--state", "unused.sqlite3"],
    ],
)
def test_invalid_purchase_cli_requests_fail_before_secret_retrieval(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    def forbidden(**kwargs: object) -> object:
        raise AssertionError("credentials must not be loaded")

    monkeypatch.setattr("susqali.app.cli.load_aws_api_credential", forbidden)
    assert main(["probe-account", *args]) == 2


@pytest.mark.parametrize("conflict", [False, True])
def test_invalid_proof_scope_fails_before_account_reads(tmp_path: Path, conflict: bool) -> None:
    class Forbidden(Purchases):
        def get(self, *args: Any, **kwargs: Any) -> PublicResponse:
            raise AssertionError("account must not be read")

    store = SQLiteStateStore(tmp_path / "proof.sqlite3")
    with pytest.raises(SusqContractError):
        probe_account(
            Forbidden(),
            economic=conflict,
            purchase_store=store,
            seed_store=store if conflict else None,
        )


def test_corrupt_purchase_state_cannot_be_replaced(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.sqlite3"
    original = b"corrupt private state"
    path.write_bytes(original)
    with pytest.raises(StateStoreError):
        probe_account(Purchases(), economic=True, purchase_store=SQLiteStateStore(path))
    assert path.read_bytes() == original


@pytest.mark.parametrize("fault", ["", "cash", "basis", "summary"])
def test_half_cent_display_values_preserve_exact_internal_purchase_accounting(
    tmp_path: Path,
    fault: str,
) -> None:
    class HalfCent(Purchases):
        def get(self, endpoint: TournamentEndpoint, *args: Any, **kwargs: Any) -> PublicResponse:
            response = super().get(endpoint, *args, **kwargs)
            from susqali.adapters.susq.readonly import _load

            data = _load(response.body)
            assert isinstance(data, dict)
            if endpoint is TournamentEndpoint.INFO:
                data["myBalance"] = Decimal("99999.23" if fault == "cash" else "99999.22")
            elif endpoint is TournamentEndpoint.POSITIONS:
                position = data["positions"][0]
                position.update(
                    quantity=-1,
                    avgCost=Decimal(".785"),
                    costBasis=Decimal(".80" if fault == "basis" else ".79"),
                )
                data["summary"]["totalCostBasis"] = Decimal(".80" if fault == "summary" else ".79")
            elif endpoint is TournamentEndpoint.ORDERS:
                data["data"][0].update(quantity=1, side="no", priceLimit=Decimal(".785"))
            elif endpoint is TournamentEndpoint.FILLS:
                data["data"][0].update(quantity=-1, side="no", price=Decimal(".785"))
            elif endpoint is TournamentEndpoint.TRANSACTIONS:
                for row in data["data"]:
                    if row["event_type"] == "trade":
                        row.update(quantity=-1, price=Decimal(".785"), settlementOption="YES")
            return PublicResponse(response.status, exact_json(data).encode())

    store = SQLiteStateStore(tmp_path / "half-cent.sqlite3")
    proof = probe_account(HalfCent(), economic=True, purchase_store=store)
    assert proof["purchase_ledger_verified"] is (not fault), proof["reason"]
    saved = store.latest()
    if not fault:
        assert saved is not None and saved.snapshot.balance == Decimal("99999.215")
        assert saved.snapshot.positions[0].cost_basis == Decimal(".785")
        assert saved.snapshot.positions[0].side.value == "no"
    else:
        assert saved is None
