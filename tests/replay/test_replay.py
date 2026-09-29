import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from susqali.domain.values import Identifier, Price, Quantity, Venue
from susqali.operations.config import AppConfig, Mode
from susqali.simulation.replay import ReplayError, ReplayInput, load_replay, replay

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/replay/foundation-v1.jsonl"


def test_hand_calculated_observation_baseline() -> None:
    events, _ = load_replay(FIXTURE)
    result = replay(events, AppConfig())
    assert (result.unique_events, result.duplicates, result.observed, result.rejected) == (
        5,
        1,
        2,
        3,
    )
    assert result.orders_submitted == 0
    assert [item.reason for item in result.observations] == [
        "observed",
        "stale_or_unhealthy",
        "incomplete_book",
        "stale_or_unhealthy",
        "observed",
    ]
    assert result == replay(iter(events), AppConfig())
    assert result.digest() == replay(events, AppConfig()).digest()


def test_saved_baseline(repo_root: Path) -> None:
    baseline = json.loads((repo_root / "tests/baselines/foundation-v1.json").read_text())
    events, input_hash = load_replay(FIXTURE)
    result = replay(events, AppConfig())
    assert input_hash == baseline["input_sha256"]
    assert result.config_hash == baseline["config_hash"]
    assert result.digest() == baseline["result_sha256"]


@given(st.integers(min_value=1, max_value=100))
def test_duplicate_delivery_is_idempotent(copies: int) -> None:
    events, _ = load_replay(FIXTURE)
    result = replay([events[0]] * copies, AppConfig())
    assert result.observed == result.unique_events == 1
    assert result.duplicates == copies - 1


def test_conflicting_duplicate_rejects_all() -> None:
    events, _ = load_replay(FIXTURE)
    altered = replace(events[0], quote=replace(events[0].quote, best_bid=Price(390000)))
    with pytest.raises(ReplayError, match="Conflicting"):
        replay([events[0], altered], AppConfig())


def test_event_id_collisions_are_isolated_by_venue_and_market() -> None:
    events, _ = load_replay(FIXTURE)
    kalshi = events[0]
    polymarket = replace(kalshi, quote=replace(kalshi.quote, venue=Venue.POLYMARKET))
    another_market = replace(
        kalshi, quote=replace(kalshi.quote, venue_market_id=Identifier("another-market"))
    )
    result = replay([kalshi, polymarket, another_market], AppConfig())
    assert (result.unique_events, result.duplicates, result.observed) == (3, 0, 3)


def test_event_id_duplicate_scope_includes_venue_and_market() -> None:
    events, _ = load_replay(FIXTURE)
    quote = events[0]
    same_stream_duplicate = quote
    different_venue_same_id = replace(quote, quote=replace(quote.quote, venue=Venue.POLYMARKET))
    result = replay([quote, same_stream_duplicate, different_venue_same_id], AppConfig())
    assert (result.unique_events, result.duplicates) == (2, 1)


@pytest.mark.parametrize("sequence", [0, 1, 3])
def test_sequence_gaps_and_out_of_order_reject_all(sequence: int) -> None:
    events, _ = load_replay(FIXTURE)
    later = replace(events[-1], quote=replace(events[-1].quote, sequence=sequence))
    with pytest.raises(ReplayError, match="Sequence"):
        replay([events[0], later], AppConfig())


def test_backwards_evaluation_clock_rejects_all() -> None:
    events, _ = load_replay(FIXTURE)
    with pytest.raises(ReplayError, match="clock"):
        replay([events[-1], events[0]], AppConfig())


def test_halted_and_zero_depth_cannot_be_observed() -> None:
    events, _ = load_replay(FIXTURE)
    result = replay(events, AppConfig(mode=Mode.HALTED))
    assert result.observed == result.orders_submitted == 0
    assert all(item.reason == "halted" for item in result.observations)
    empty = replace(events[0], quote=replace(events[0].quote, bid_size=Quantity(0)))
    assert replay([empty], AppConfig()).observations[0].reason == "incomplete_book"
    ask_only = replace(
        events[0], quote=replace(events[0].quote, best_bid=None, bid_size=Quantity(0))
    )
    assert replay([ask_only], AppConfig()).observations[0].best_bid_ticks is None


def test_clock_skew_and_freshness_configuration() -> None:
    events, _ = load_replay(FIXTURE)
    future = replace(
        events[0],
        quote=replace(
            events[0].quote, event_timestamp=events[0].evaluated_at + timedelta(microseconds=1)
        ),
    )
    assert replay([future], AppConfig()).observed == 0
    result = replay(events, AppConfig(maximum_reference_age_ms=500))
    assert result.observed == 0
    assert result.digest() != replay(events, AppConfig()).digest()


def test_event_limit_and_type(monkeypatch: pytest.MonkeyPatch) -> None:
    events, _ = load_replay(FIXTURE)
    monkeypatch.setattr("susqali.simulation.replay.MAX_EVENTS", 1)
    with pytest.raises(ReplayError):
        replay(events, AppConfig())
    with pytest.raises(ReplayError):
        replay([None], AppConfig())  # type: ignore[list-item]
    with pytest.raises(ReplayError):
        ReplayInput(None, events[0].evaluated_at)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "mutation",
    [
        "unknown_field",
        "missing_field",
        "wrong_version",
        "boolean_version",
        "unknown_market",
        "market_not_object",
        "unknown_office",
        "unknown_venue",
        "unknown_status",
        "float_price",
        "string_quantity",
        "naive_timestamp",
        "crossed_book",
        "not_string",
        "duplicate_json_key",
        "truncated",
        "blank_row",
        "empty",
        "not_object",
        "invalid_utf8",
    ],
)
def test_invalid_files_fail_without_partial_results(tmp_path: Path, mutation: str) -> None:
    row: dict[str, Any] = json.loads(FIXTURE.read_text().splitlines()[0])
    match mutation:
        case "unknown_field":
            row["private"] = "should-not-be-logged"
        case "missing_field":
            del row["status"]
        case "wrong_version":
            row["schema_version"] = 2
        case "boolean_version":
            row["schema_version"] = True
        case "unknown_market":
            row["market"]["unknown"] = 1
        case "market_not_object":
            row["market"] = 0
        case "unknown_office":
            row["market"]["office"] = "other"
        case "unknown_venue":
            row["venue"] = "other"
        case "unknown_status":
            row["status"] = "other"
        case "float_price":
            row["bid_ticks"] = 1.0
        case "string_quantity":
            row["bid_size"] = "1"
        case "naive_timestamp":
            row["event_timestamp"] = "2026-09-28T12:00:00"
        case "crossed_book":
            row["bid_ticks"] = 999999
        case "not_string":
            row["event_id"] = 4
    payload = json.dumps(row).encode()
    match mutation:
        case "duplicate_json_key":
            payload = b'{"schema_version":1,"schema_version":1}'
        case "truncated":
            payload = payload[:-1]
        case "blank_row":
            payload += b"\n\n"
        case "empty":
            payload = b""
        case "not_object":
            payload = b"[]"
        case "invalid_utf8":
            payload = b"\xff"
    path = tmp_path / "invalid.jsonl"
    path.write_bytes(payload)
    with pytest.raises(ReplayError) as caught:
        load_replay(path)
    assert "should-not-be-logged" not in str(caught.value)


def test_missing_and_oversized_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ReplayError):
        load_replay(tmp_path / "missing")
    monkeypatch.setattr("susqali.simulation.replay.MAX_BYTES", 8)
    with pytest.raises(ReplayError):
        load_replay(FIXTURE)


def test_control_market_parser(tmp_path: Path) -> None:
    row = json.loads(FIXTURE.read_text().splitlines()[0])
    row["market"].update({"office": "house_control", "district": None, "jurisdiction": "US"})
    path = tmp_path / "control.jsonl"
    path.write_text(json.dumps(row))
    events, _ = load_replay(path)
    assert events[0].quote.market.district is None


def test_replay_restart_and_process_hash_seed_independence(repo_root: Path, tmp_path: Path) -> None:
    command = [
        sys.executable,
        "-P",
        "-m",
        "susqali.app.cli",
        "--config",
        str(repo_root / "config/defaults.toml"),
        "--risk",
        str(repo_root / "config/risk.toml"),
        "replay",
        str(FIXTURE),
    ]
    outputs = []
    for seed in ("1", "93"):
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in ("PYTHONPATH", "PYTHONHOME", "BOT_MODE")
        }
        env["PYTHONHASHSEED"] = seed
        result = subprocess.run(
            command, cwd=tmp_path, env=env, capture_output=True, text=True, check=True
        )
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1]
    assert json.loads(outputs[0])["result"]["orders_submitted"] == 0


def test_same_market_distinct_venue_sequences_are_independent() -> None:
    events, _ = load_replay(FIXTURE)
    independent = replace(
        events[0],
        quote=replace(
            events[0].quote,
            event_id=Identifier("demo:independent"),
            venue_market_id=Identifier("other-market"),
            sequence=500,
        ),
    )
    assert replay([events[0], independent], AppConfig()).observed == 2
