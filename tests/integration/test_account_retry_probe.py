from pathlib import Path

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.account_retry import RetryingAccountReads
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.app.account_probe import probe_account
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.execution.state_store import SQLiteStateStore
from tests.integration.test_seed_account_reconciliation import Opening


class FlakyOpening(Opening):
    def __init__(self, *, changed: bool) -> None:
        super().__init__(changed=changed)
        self.attempts = 0

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        if endpoint is TournamentEndpoint.TRANSACTIONS:
            self.attempts += 1
            if self.attempts == 1:
                raise PublicReadError("network_unavailable")
        return super().get(endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor)


@pytest.mark.parametrize("changed", [False, True])
def test_retry_cannot_bypass_bracketed_account_consistency(tmp_path: Path, changed: bool) -> None:
    path = tmp_path / "shared.sqlite3"
    state = SQLiteStateStore(path)
    intents = SQLiteIntentStore(path)
    source = FlakyOpening(changed=changed)
    result = probe_account(
        RetryingAccountReads(source, sleeper=lambda _: None),
        economic=True,
        purchase_store=state,
        intent_store=intents,
    )
    assert source.attempts == 3
    assert result["linked_purchase_budget_verified"] is (not changed)
    assert (state.latest() is not None) is (not changed)
    assert not result["order_submission_available"] and not result["account_reconciled"]
