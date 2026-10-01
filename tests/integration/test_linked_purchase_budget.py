from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.adapters.susq.readonly import _load
from susqali.app.account_probe import probe_account
from susqali.app.cli import main
from susqali.domain.values import Identifier, Quantity
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.orders import OrderEvent, OrderEventKind, OrderStatus
from susqali.execution.state_store import SQLiteStateStore
from susqali.execution.susq_orders import IdempotencyKey
from susqali.storage.source import exact_json
from tests.integration.test_durable_order_recovery import LOCAL, PROVENANCE, T0, command
from tests.integration.test_purchase_account_proof import Purchases


def journal(path: Path) -> SQLiteIntentStore:
    store = SQLiteIntentStore(path)
    saved = store.register(LOCAL, command(), PROVENANCE, at=T0)
    for seq, event in enumerate(
        (
            OrderEvent(OrderEventKind.SUBMIT),
            OrderEvent(OrderEventKind.ACKNOWLEDGE, venue_order_id=Identifier("1")),
            OrderEvent(OrderEventKind.PARTIAL_FILL, Quantity(3), fill_id=Identifier("1")),
        ),
        start=1,
    ):
        saved = store.event(
            LOCAL,
            Identifier("event-" + str(seq)),
            event,
            at=T0 + timedelta(seconds=seq),
            expected_revision=saved.revision,
        )
    return store


class Linked(Purchases):
    def get(self, endpoint: TournamentEndpoint, *args: Any, **kwargs: Any) -> PublicResponse:
        result = super().get(endpoint, *args, **kwargs)
        if endpoint is TournamentEndpoint.ORDERS:
            value = _load(result.body)
            assert isinstance(value, dict)
            value["data"][0].update(open=True, quantity=1)
            return PublicResponse(200, exact_json(value).encode())
        return result


def test_bracketed_account_proof_preserves_local_orders_and_private_budget(tmp_path: Path) -> None:
    intents = journal(tmp_path / "intents.sqlite3")
    state = SQLiteStateStore(tmp_path / "account.sqlite3")
    result = probe_account(Linked(), economic=True, purchase_store=state, intent_store=intents)
    assert result["linked_purchase_budget_verified"] and not result["unresolved_orders"]
    assert result["purchase_ledger_persisted"] and result["account_reconciled"] is False
    assert result["order_submission_available"] is False
    saved = state.latest()
    assert saved is not None and saved.snapshot.orders == tuple(
        item.state for item in intents.all()
    )
    repeated = probe_account(Linked(), economic=True, purchase_store=state, intent_store=intents)
    assert repeated["linked_purchase_budget_verified"] and repeated["purchase_state_revision"] == 2
    assert "99998.74" not in exact_json(result) and "local-one" not in exact_json(result)


@pytest.mark.parametrize(
    "fault", ["cash", "position", "basis", "summary", "settled", "changed", "sell"]
)
def test_failed_account_proof_does_not_persist_or_release_orders(
    tmp_path: Path, fault: str
) -> None:
    intents = journal(tmp_path / "intents.sqlite3")
    prior = intents.all()
    state = SQLiteStateStore(tmp_path / "account.sqlite3")
    result = probe_account(Linked(fault), economic=True, purchase_store=state, intent_store=intents)
    assert not result["linked_purchase_budget_verified"] and state.latest() is None
    assert intents.all() == prior and result["order_submission_available"] is False


def test_journal_changes_during_reads_fail_closed(tmp_path: Path) -> None:
    intents = journal(tmp_path / "intents.sqlite3")

    class Changing(Linked):
        def get(self, endpoint: TournamentEndpoint, *args: Any, **kwargs: Any) -> PublicResponse:
            if endpoint is TournamentEndpoint.POSITIONS and self.position_reads == 1:
                intents.register(
                    Identifier("other-order"),
                    replace(command(), idempotency_key=IdempotencyKey("other-key")),
                    PROVENANCE,
                    at=T0 + timedelta(seconds=4),
                )
            return super().get(endpoint, *args, **kwargs)

    state = SQLiteStateStore(tmp_path / "account.sqlite3")
    result = probe_account(Changing(), economic=True, purchase_store=state, intent_store=intents)
    assert not result["linked_purchase_budget_verified"] and state.latest() is None
    assert result["reason"] == "account_budget_journal_changed_during_reads"


def test_invalid_intent_cli_scope_fails_before_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(**kwargs: object) -> object:
        raise AssertionError("credentials must not be read")

    monkeypatch.setattr("susqali.app.cli.load_aws_api_credential", forbidden)
    assert main(["probe-account", "--intents", "unused.sqlite3"]) == 2


def test_linked_unknown_order_keeps_global_unresolved_flag(tmp_path: Path) -> None:
    intents = journal(tmp_path / "intents.sqlite3")
    prior = intents.latest(LOCAL)
    assert prior is not None
    intents.event(
        LOCAL,
        Identifier("mismatch"),
        OrderEvent(OrderEventKind.RECONCILIATION_MISMATCH),
        at=T0 + timedelta(seconds=4),
        expected_revision=prior.revision,
    )
    state = SQLiteStateStore(tmp_path / "account.sqlite3")
    result = probe_account(Linked(), economic=True, purchase_store=state, intent_store=intents)
    assert result["linked_purchase_budget_verified"] and result["unresolved_orders"]
    saved = state.latest()
    assert (
        saved is not None and saved.snapshot.orders[0].status is OrderStatus.RECONCILIATION_REQUIRED
    )
