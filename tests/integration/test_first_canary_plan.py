from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Venue
from susqali.execution.canary_plan import CanaryPlanError, prepare_first_canary
from susqali.execution.intent_store import IntentProvenance, IntentStoreError, SQLiteIntentStore
from susqali.execution.state_store import AccountSnapshot, SQLiteStateStore
from susqali.execution.susq_orders import IdempotencyKey
from susqali.finance.decision import evaluate_financial_decision
from susqali.operations.canary_config import load_canary_policy
from susqali.risk.engine import RiskLimits
from susqali.risk.portfolio import PortfolioLimits
from tests.unit.test_financial_decision import MARKET, NOW, request
from tests.unit.test_purchase_ledger import TID, seed


def setup(path: Path) -> tuple[SQLiteIntentStore, dict[str, Any]]:
    policy = load_canary_policy()
    inputs = request(
        risk_limits=RiskLimits(Decimal(100), Decimal(1000), Decimal(99000)),
        portfolio_limits=PortfolioLimits(
            Decimal(1000), Decimal(1000), Decimal(1000), Decimal(1000)
        ),
    )
    inputs = replace(
        inputs,
        state=CanonicalMarketState(
            tuple(
                replace(
                    stream,
                    key=replace(stream.key, venue_market_id=Identifier("36")),
                    quote=replace(stream.quote, venue_market_id=Identifier("36")),
                )
                if stream.key.venue is Venue.SUSQ and stream.quote is not None
                else stream
                for stream in inputs.state.streams
            )
        ),
        edge_config=replace(inputs.edge_config, per_contract_cost=Decimal(".01")),
    )
    decision = evaluate_financial_decision(inputs)
    assert decision.intent is not None
    store = SQLiteIntentStore(path)
    account = SQLiteStateStore(path).append_with_economic_history(
        "flat",
        AccountSnapshot(NOW, Decimal(100000), (), ()),
        (replace(seed(), amount=Decimal(100000)),),
        tournament_id=TID,
        proof_scope="linked_one_side_purchase_budget",
    )
    return store, dict(
        inputs=inputs,
        account=account,
        policy=policy,
        execution_market=MARKET,
        exchange_id=Identifier("36"),
        tournament_id=Identifier(TID),
        local_id=Identifier("first-canary"),
        idempotency_key=IdempotencyKey("first-canary-key"),
        provenance=IntentProvenance(
            decision.intent.timing_intent.intent_id,
            policy.configuration_hash,
            "b" * 64,
            "c" * 64,
            account.revision,
        ),
        fee_reserve=Decimal(".10"),
        expiration_at=NOW + timedelta(minutes=1),
        at=NOW,
    )


def test_financial_proposal_reserves_its_exact_reviewed_price_size_and_actual_cash(
    tmp_path: Path,
) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    result = prepare_first_canary(store, **kwargs)
    candidate = result.decision.intent
    assert candidate is not None
    assert result.reserved.command.limit_price == candidate.limit_price
    assert result.reserved.command.quantity == candidate.quantity
    assert result.reserved.cash_admission is not None
    assert result.reserved.cash_admission.available_before == Decimal(100000)
    assert not result.submission_authorized
    assert not candidate.timing_intent.submission_authorized
    with pytest.raises(CanaryPlanError, match="scope_or_policy"):
        prepare_first_canary(store, **kwargs)


@pytest.mark.parametrize(
    "fault",
    [
        "stale",
        "mapping",
        "kill",
        "cash",
        "decision",
        "config",
        "revision",
        "fees",
        "scenario",
        "proof",
        "exchange",
    ],
)
def test_first_canary_rejects_bad_provenance_inputs_and_evidence(
    tmp_path: Path, fault: str
) -> None:
    store, kwargs = setup(tmp_path / "shared.sqlite3")
    inputs = kwargs["inputs"]
    if fault == "stale":
        kwargs["at"] = NOW + timedelta(seconds=6)
    elif fault == "mapping":
        kwargs["inputs"] = replace(inputs, mapping_approved=False)
    elif fault == "kill":
        kwargs["inputs"] = replace(
            inputs, portfolio_snapshot=replace(inputs.portfolio_snapshot, kill_switch_active=True)
        )
    elif fault == "cash":
        # An optimistic template cannot override the supplied real snapshot.
        kwargs["account"] = replace(
            kwargs["account"], snapshot=AccountSnapshot(NOW, Decimal(99000), (), ())
        )
    elif fault == "decision":
        kwargs["provenance"] = replace(kwargs["provenance"], decision_id=Identifier("wrong"))
    elif fault == "config":
        kwargs["provenance"] = replace(kwargs["provenance"], configuration_hash="d" * 64)
    elif fault == "revision":
        kwargs["provenance"] = replace(kwargs["provenance"], account_revision=2)
    elif fault == "fees":
        kwargs["fee_reserve"] = Decimal(2)
    elif fault == "scenario":
        kwargs["inputs"] = replace(
            inputs,
            portfolio_limits=PortfolioLimits(
                Decimal(10000), Decimal(10000), Decimal(10000), Decimal(10000)
            ),
        )
    elif fault == "exchange":
        kwargs["exchange_id"] = Identifier("37")
    else:
        store = SQLiteIntentStore(tmp_path / "unlinked.sqlite3")
    with pytest.raises((CanaryPlanError, IntentStoreError)):
        prepare_first_canary(store, **kwargs)
    assert store.all() == ()
