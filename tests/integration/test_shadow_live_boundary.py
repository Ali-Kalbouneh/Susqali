import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.normalize import from_susq_market_detail
from susqali.adapters.susq.readonly import SusqContractError, parse_tournament_market_detail
from susqali.app.shadow import run_unapproved_shadow
from susqali.domain.events import SourceStatus
from susqali.domain.values import Identifier
from susqali.operations.config import AppConfig, ConfigurationError, Mode
from susqali.simulation.recorded import RecordedEvent, load_bot_recording
from tests.replay.test_bot_recording import COSTS, policy


def test_whole_system_shadow_replays_identically_and_cannot_enable_mapping(repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    app = AppConfig(mode=Mode.SHADOW)
    first = run_unapproved_shadow(
        events, (policy(),), app=app, starting_balance=Decimal(100000), costs=COSTS
    )
    second = run_unapproved_shadow(
        events, (policy(),), app=app, starting_balance=Decimal(100000), costs=COSTS
    )
    assert first.digest() == second.digest()
    assert first.cash == 100000 and first.final_net_pnl == 0
    assert first.orders_submitted == 0
    assert all(d.fill is None and d.disposition == "reject" for d in first.decisions)
    assert first.decisions[0].reason == "mapping_unapproved"
    assert all(not snapshot.orders and not snapshot.positions for _, snapshot in first.snapshots)


@pytest.mark.parametrize("mode", [Mode.RESEARCH, Mode.REPLAY, Mode.HALTED])
def test_shadow_bridge_rejects_other_modes(mode: Mode, repo_root: Path) -> None:
    events, _ = load_bot_recording(repo_root / "tests/fixtures/replay/bot-v1.jsonl")
    with pytest.raises(ConfigurationError):
        run_unapproved_shadow(
            events,
            (policy(),),
            app=AppConfig(mode=mode),
            starting_balance=Decimal(100000),
            costs=COSTS,
        )


def current_detail(repo_root: Path) -> dict[str, Any]:
    raw = json.loads((repo_root / "tests/fixtures/susq/tournament_market_detail.json").read_bytes())
    raw["thumbnailUrl"] = None
    raw["exchanges"][0]["asOf"] = {"sequence": 4817, "at": policy().evaluated_at.isoformat()}
    return dict(raw)


def test_engine_capture_has_source_time_but_database_read_stays_degraded(repo_root: Path) -> None:
    raw = current_detail(repo_root)
    template = policy()
    observed = template.evaluated_at + timedelta(seconds=1)
    for versioned in (True, False):
        if not versioned:
            raw["exchanges"][0]["asOf"] = None
        detail = parse_tournament_market_detail(json.dumps(raw))
        quote = from_susq_market_detail(
            detail,
            exchange_id=Identifier("exchange-36"),
            expected_option="YES",
            market=template.market,
            observed_at=observed,
        )
        assert quote.status is (SourceStatus.HEALTHY if versioned else SourceStatus.DEGRADED)
        assert quote.is_fresh(observed, 5000) is versioned
        assert not quote.is_fresh(observed + timedelta(seconds=6), 5000)
        assert quote.sequence is None  # snapshot version is not a delta cursor
        events = (
            RecordedEvent(quote.event_id, observed, "snapshot", template.market, quote=quote),
            RecordedEvent(
                Identifier("eval"),
                observed + timedelta(microseconds=1),
                "evaluate",
                template.market,
            ),
        )
        result = run_unapproved_shadow(
            events,
            (template,),
            app=AppConfig(mode=Mode.SHADOW),
            starting_balance=Decimal(100000),
            costs=COSTS,
        )
        assert result.decisions[0].reason == "mapping_unapproved"
        assert result.orders_submitted == 0


@pytest.mark.parametrize(
    "version",
    [
        {},
        {"sequence": True, "at": "2026-10-01T12:00:00Z"},
        {"sequence": -1, "at": "2026-10-01T12:00:00Z"},
        {"sequence": 1, "at": "2026-10-01T12:00:00"},
        {"sequence": 1, "at": "bad"},
        {"sequence": 1, "at": "2026-10-01T12:00:00Z", "extra": 1},
    ],
)
def test_engine_version_contract_rejects_ambiguous_time_or_sequence(
    repo_root: Path, version: object
) -> None:
    raw = current_detail(repo_root)
    raw["exchanges"][0]["asOf"] = version
    with pytest.raises(SusqContractError):
        parse_tournament_market_detail(json.dumps(raw))
