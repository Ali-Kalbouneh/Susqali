import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import susqali.app.production as production
from susqali.adapters.public_http import PublicReadError
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.readonly import TournamentExchange, TournamentMarket
from susqali.app.canary_runtime import run_first_canary_session
from susqali.app.cli import main
from susqali.domain.market_state import CanonicalMarketState
from susqali.domain.values import Identifier, Price, Quantity, Venue
from susqali.execution.dispatch import SubmissionResponse
from susqali.execution.intent_store import SQLiteIntentStore
from susqali.finance.decision import evaluate_financial_decision
from susqali.operations.capture_markets import load_capture_markets
from susqali.operations.secrets import ApiCredential
from susqali.storage.decisions import DecisionJournal
from susqali.storage.source import exact_json
from tests.contract.test_susq_account import UUID as TID
from tests.contract.test_susq_receipts import response
from tests.integration.test_canary_startup import Reader
from tests.integration.test_first_canary_plan import setup


@pytest.mark.parametrize("age_ms", [1000, 4000, 6000])
def test_production_canary_distinguishes_age_uncertainty_from_stale_data(
    tmp_path: Path, age_ms: int
) -> None:
    _, options = setup(tmp_path / "template.sqlite3")
    at = options["at"]
    observed = at - timedelta(milliseconds=age_ms)
    state = CanonicalMarketState()
    for stream in options["inputs"].state.streams:
        assert stream.quote is not None
        reference = stream.key.venue is not Venue.SUSQ
        state = state.accept_snapshot(
            replace(
                stream.quote,
                event_timestamp=observed,
                received_timestamp=observed,
                best_bid=Price.from_string("0.135" if reference else "0.235"),
                best_ask=Price.from_string("0.145" if reference else "0.240"),
            )
        )
    candidate = production.reference_candidate(
        load_capture_markets(("318",))[0],
        state,
        options["account"],
        at,
        tournament_id=TID,
        mapping_hash="b" * 64,
        model_hash="c" * 64,
    )
    assert candidate is not None
    decision = evaluate_financial_decision(candidate.inputs)
    if age_ms > 5000:
        assert decision.reason.value == "required_quote_missing_or_stale"
        assert decision.intent is None
    else:
        assert decision.intent is not None
        assert decision.intent.side.value == "no"
        assert decision.uncertainty is not None
        assert Decimal("0.01") <= decision.uncertainty.value <= Decimal("0.02")
        assert candidate.fee_reserve == candidate.inputs.edge_config.per_contract_cost


def test_reference_candidate_uses_existing_engine_and_keeps_whole_order_size(
    tmp_path: Path,
) -> None:
    _, options = setup(tmp_path / "template.sqlite3")
    item = load_capture_markets(("318",))[0]
    candidate = production.reference_candidate(
        item,
        options["inputs"].state,
        options["account"],
        options["at"],
        tournament_id=TID,
        mapping_hash="b" * 64,
        model_hash="c" * 64,
    )
    assert candidate is not None
    assert candidate.inputs.requested_quantity == Quantity(1)
    assert candidate.exchange_id.value == "36"
    assert candidate.inputs.risk_snapshot.free_balance == Decimal(100000)
    assert (
        production.reference_candidate(
            item,
            CanonicalMarketState(),
            options["account"],
            options["at"],
            tournament_id=TID,
            mapping_hash="b" * 64,
            model_hash="c" * 64,
        )
        is None
    )


@pytest.mark.parametrize("execute", [False, True])
@pytest.mark.parametrize("repeated", [False, True])
def test_production_runs_real_controller_and_durable_decisions_with_explicit_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    execute: bool,
    repeated: bool,
) -> None:
    _, options = setup(tmp_path / "template.sqlite3")
    at = datetime.now(UTC)
    state = CanonicalMarketState()
    for stream in options["inputs"].state.streams:
        assert stream.quote is not None
        state = state.accept_snapshot(
            replace(
                stream.quote,
                event_timestamp=at,
                received_timestamp=at,
                best_bid=(
                    Price.from_string("0.89")
                    if stream.key.venue is not Venue.SUSQ
                    else stream.quote.best_bid
                ),
                best_ask=(
                    Price.from_string("0.91")
                    if stream.key.venue is not Venue.SUSQ
                    else stream.quote.best_ask
                ),
            )
        )
    monkeypatch.setenv("SUSQALI_RELEASE_REVISION", "a" * 40)
    monkeypatch.setattr(
        production, "load_aws_api_credential", lambda **kw: ApiCredential("synthetic")
    )
    monkeypatch.setattr(production, "load_aws_secret_text", lambda **kw: "synthetic")
    monkeypatch.setattr("susqali.app.production.KalshiCredentials.from_pem", lambda *a: object())

    class UnavailableAfterOrder(Reader):
        def get_order(self, *args: Any, **kwargs: Any) -> Any:
            raise PublicReadError("network_unavailable")

    monkeypatch.setattr(production, "TournamentReadTransport", lambda *a: UnavailableAfterOrder())
    monkeypatch.setattr(
        production,
        "read_tournament_catalog",
        lambda *a: TournamentCatalog(
            "midterm-elections",
            (
                TournamentMarket(
                    Identifier("318"),
                    "synthetic",
                    "open",
                    (),
                    False,
                    False,
                    (TournamentExchange(Identifier("36"), "YES", None, None),),
                ),
            ),
            1,
        ),
    )
    monkeypatch.setattr(production, "tournament_identity", lambda *a: TID)
    monkeypatch.setattr(
        production,
        "probe_rules",
        lambda *a, **kw: {
            "identity_checks_passed": True,
            "susq_structured_election_identity_verified": True,
        },
    )
    sends = []

    def transport(credential: Any, command: Any, authorize: Any, clock: Any, **kwargs: Any) -> Any:
        assert execute

        def send(request: Any) -> SubmissionResponse:
            assert authorize() is True
            sends.append(request)
            return SubmissionResponse(
                200,
                exact_json(
                    response(
                        quantity=1,
                        remainingQuantity=1,
                        quantityTraded=0,
                        fillPrice=None,
                        totalCost=Decimal(0),
                        price=command.limit_price.decimal(),
                        side=command.side.value,
                    )
                ).encode(),
            )

        return send

    monkeypatch.setattr(production, "TournamentOrderTransport", transport)
    monkeypatch.setattr(
        production, "TournamentCancellationTransport", lambda *a: pytest.fail("shadow cancel")
    )

    async def feed(*args: Any, **kwargs: Any) -> None:
        kwargs["on_state"](state)
        await asyncio.Event().wait()

    async def bounded(*args: Any, **kwargs: Any) -> Any:
        return await run_first_canary_session(*args, **kwargs, maximum_cycles=1)

    monkeypatch.setattr(production, "capture_competition_connected", feed)
    monkeypatch.setattr(production, "run_first_canary_session", bounded)
    directory = tmp_path / "bot"
    result = asyncio.run(
        production.run_production_bot(
            directory=directory,
            market_ids=("318",),
            submission_enabled=execute,
            repeated_trading=repeated,
        )
    )
    assert result["shadow"] is (not execute) and result["attempts"] == int(execute)
    assert result["evaluations"] == result["account_checks"] == 1
    assert len(sends) == int(execute)
    intents = SQLiteIntentStore(directory / "account.sqlite3").all()
    assert len(intents) == int(execute)
    # The fake account reader cannot prove a post-order portfolio; keep the claim
    # unresolved rather than treating the simulated receipt as reconciliation.
    assert result["orders_reconciled"] is (not execute)
    journal = DecisionJournal(next(directory.glob("decisions-*.sqlite3")), code_revision="a" * 40)
    assert len(journal.replay()[0]) == 1


@pytest.mark.parametrize("execute", [False, True])
@pytest.mark.parametrize("repeated", [False, True])
def test_cli_production_is_shadow_by_default_and_requires_explicit_execution(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    execute: bool,
    repeated: bool,
) -> None:
    async def runner(**kwargs: Any) -> dict[str, object]:
        assert kwargs["submission_enabled"] is execute
        assert kwargs["repeated_trading"] is repeated
        assert kwargs["market_ids"] == ("318", "319")
        assert kwargs["profile"] is None
        return {"orders_reconciled": True, "evaluations": 1, "reason": "shadow_evaluation"}

    monkeypatch.setattr("susqali.app.cli.run_production_bot", runner)
    assert (
        main(
            [
                "run-bot",
                "--instance-role",
                *(["--execute"] if execute else []),
                *(["--repeated-trading"] if repeated else []),
            ]
        )
        == 0
    )
    assert "orders_reconciled" in capsys.readouterr().out


@pytest.mark.parametrize("duration", [0, 1801, True])
def test_invalid_session_cannot_read_secrets_or_start_feeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    duration: int,
) -> None:
    monkeypatch.setattr(
        production, "load_aws_api_credential", lambda **kw: pytest.fail("secret read")
    )
    with pytest.raises(ValueError, match="session_configuration_invalid"):
        asyncio.run(
            production.run_production_bot(
                directory=tmp_path,
                market_ids=("318",),
                duration_seconds=duration,
            )
        )


def test_cli_reports_session_failure_without_private_error_text(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from susqali.storage.decisions import DecisionJournalError

    async def failed(**kw: Any) -> Any:
        raise DecisionJournalError("private runtime detail")

    monkeypatch.setattr("susqali.app.cli.run_production_bot", failed)
    assert main(["run-bot"]) == 2
    assert "private runtime detail" not in capsys.readouterr().out
