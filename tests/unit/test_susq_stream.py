import json
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.streaming import StreamError
from susqali.adapters.susq.readonly import parse_tournament_market_detail
from susqali.adapters.susq.stream import TournamentStreamState

TID = "00000000-0000-0000-0000-000000000001"


def state(repo_root: Path) -> TournamentStreamState:
    raw = json.loads((repo_root / "tests/fixtures/susq/tournament_market_detail.json").read_text())
    raw["id"] = "318"
    raw["exchanges"][0]["id"] = "36"
    raw["exchanges"][0]["asOf"] = {"sequence": 10, "at": "2026-10-01T12:00:00Z"}
    return TournamentStreamState(parse_tournament_market_detail(json.dumps(raw)), TID, 5)


def batch() -> dict[str, Any]:
    return {
        "delivery": {"revision": 6, "previousRevision": 5},
        "trades": [],
        "bookDirty": [],
        "marketSettled": [],
        "books": [
            {
                "exchangeId": 36,
                "asOf": {"sequence": 11, "at": "2026-10-01T12:00:01Z"},
                "nextExpiryAt": None,
                "bids": [{"price": Decimal("0.43"), "quantity": Decimal(10)}],
                "asks": [{"price": Decimal("0.46"), "quantity": Decimal(5)}],
            }
        ],
    }


def test_newer_pushed_book_and_duplicate_revision_apply_by_book_version(repo_root: Path) -> None:
    first = state(repo_root).accept_batch(batch())
    assert not first.resync_required and first.revision == 6
    assert first.detail.exchanges[0].best_bid == Decimal("0.43")
    raw = batch()
    raw["books"][0]["asOf"]["sequence"] = 12
    raw["books"][0]["bids"][0]["price"] = Decimal("0.44")
    # Duplicate batch arrays are ignored, but newer books still apply.
    raw["trades"] = [{"sequence": None}]
    second = first.accept_batch(raw)
    assert not second.resync_required
    assert second.detail.exchanges[0].best_bid == Decimal("0.44")
    assert second.accept_batch(batch()).detail == second.detail


def test_gaps_compact_missing_trade_sequence_and_expiry_force_rest(repo_root: Path) -> None:
    changes: tuple[Callable[[dict[str, Any]], None], ...] = (
        lambda x: x["delivery"].update(previousRevision=6, revision=7),
        lambda x: x.update(resyncRequired=True),
        lambda x: x["books"][0].update(nextExpiryAt="2026-10-01T12:00:05Z"),
        lambda x: x.update(trades=[{"sequence": None, "marketId": 318, "tournamentId": TID}]),
        lambda x: x.update(marketSettled=[{"marketId": 318, "tournamentId": TID}]),
    )
    for modify in changes:
        raw = batch()
        modify(raw)
        assert state(repo_root).accept_batch(raw).resync_required
    assert (
        state(repo_root)
        .accept_batch({"delivery": {"revision": 8, "previousRevision": 5}, "resyncRequired": True})
        .resync_required
    )


@pytest.mark.parametrize(
    "change",
    [
        "delivery",
        "revision",
        "flag",
        "books",
        "book_fields",
        "exchange",
        "duplicate",
        "null_version",
        "expiry",
        "crossed",
        "arrays",
        "scope",
        "trade_scope",
    ],
)
def test_malformed_or_wrong_scope_batch_fails_closed(repo_root: Path, change: str) -> None:
    raw = batch()
    if change == "delivery":
        raw["delivery"] = None
    elif change == "revision":
        raw["delivery"]["revision"] = True
    elif change == "flag":
        raw["resyncRequired"] = 1
    elif change == "books":
        raw["books"] = {}
    elif change == "book_fields":
        raw["books"][0]["extra"] = 1
    elif change == "exchange":
        raw["books"][0]["exchangeId"] = "36"
    elif change == "duplicate":
        raw["books"].append(raw["books"][0])
    elif change == "null_version":
        raw["books"][0]["asOf"] = None
    elif change == "expiry":
        raw["books"][0]["nextExpiryAt"] = 1
    elif change == "crossed":
        raw["books"][0]["asks"][0]["price"] = Decimal("0.42")
    elif change == "arrays":
        del raw["trades"]
    elif change == "scope":
        raw["bookDirty"] = [{"marketId": 318, "tournamentId": "wrong"}]
    elif change == "trade_scope":
        raw["trades"] = [{"marketId": 319, "tournamentId": TID, "sequence": 5}]
    with pytest.raises(ValueError):
        state(repo_root).accept_batch(raw)


def test_rest_never_overwrites_a_newer_version_but_null_stays_unversioned(repo_root: Path) -> None:
    old = state(repo_root)
    latest = old.accept_batch(batch())
    restored = latest.accept_rest(old.detail)
    assert restored.detail.exchanges[0].as_of == latest.detail.exchanges[0].as_of
    database = replace(old.detail, exchanges=(replace(old.detail.exchanges[0], as_of=None),))
    assert latest.accept_rest(database).detail.exchanges[0].as_of is None
    for detail in (
        replace(old.detail, title="changed"),
        replace(old.detail, exchanges=()),
        replace(old.detail, exchanges=(replace(old.detail.exchanges[0], option="NO"),)),
    ):
        with pytest.raises(StreamError):
            latest.accept_rest(detail)


def test_same_sequence_newer_capture_clock_applies(repo_root: Path) -> None:
    raw = batch()
    raw["books"][0]["asOf"]["sequence"] = 10
    result = state(repo_root).accept_batch(raw)
    assert result.detail.exchanges[0].best_bid == Decimal("0.43")
