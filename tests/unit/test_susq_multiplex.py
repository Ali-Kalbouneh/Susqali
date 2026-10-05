from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.streaming import StreamError
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.multiplex import TournamentMultiplexer
from susqali.adapters.susq.readonly import TournamentExchange, TournamentMarket
from susqali.domain.values import Identifier
from tests.unit.test_susq_stream import TID, batch, state


def mux(repo_root: Path) -> TournamentMultiplexer:
    detail = state(repo_root).detail
    row = TournamentMarket(
        detail.market_id,
        detail.title,
        detail.status,
        (),
        False,
        False,
        tuple(TournamentExchange(e.exchange_id, e.option, None, None) for e in detail.exchanges),
    )
    second = replace(
        row,
        market_id=Identifier("319"),
        exchanges=(replace(row.exchanges[0], exchange_id=Identifier("37")),),
    )
    return TournamentMultiplexer(TournamentCatalog("midterm-elections", (row, second), 1), TID)


def topic(identifier: str) -> str:
    return f"realtime:tournament:{TID}:market:{identifier}"


def test_two_topics_keep_independent_versions_and_gap_latches(repo_root: Path) -> None:
    subject = mux(repo_root)
    first = state(repo_root).detail
    second = replace(
        first,
        market_id=Identifier("319"),
        exchanges=(replace(first.exchanges[0], exchange_id=Identifier("37")),),
    )
    subject.snapshot(first)
    subject.snapshot(second)
    raw = batch()
    subject.broadcast(topic("318"), {"event": "market_batch", "payload": raw})
    assert subject.states["319"].revision is None
    raw["delivery"].update(previousRevision=9, revision=10)
    result = subject.broadcast(topic("318"), {"event": "market_batch", "payload": raw})
    assert result is not None and result.resync_required
    raw["delivery"].update(previousRevision=10, revision=11)
    result = subject.broadcast(topic("318"), {"event": "market_batch", "payload": raw})
    assert result is not None and result.resync_required
    assert not subject.snapshot(first).resync_required
    subject.invalidate_all()
    assert all(s.revision is None and s.resync_required for s in subject.states.values())


def test_early_broadcast_cannot_initialize_book_and_dirty_requires_rest(repo_root: Path) -> None:
    subject = mux(repo_root)
    assert subject.broadcast(topic("318"), {"event": "market_batch", "payload": batch()}) is None
    assert not subject.states
    subject.invalidate_market("319")
    subject.snapshot(state(repo_root).detail)
    result = subject.broadcast(topic("318"), {"event": "book_dirty", "payload": {}})
    assert result is not None and result.resync_required
    with pytest.raises(StreamError):
        subject.invalidate_market("999")


@pytest.mark.parametrize("kind", ["title", "status", "exchange", "market"])
def test_rest_identity_changes_are_rejected(repo_root: Path, kind: str) -> None:
    detail = state(repo_root).detail
    if kind == "title":
        detail = replace(detail, title="changed")
    elif kind == "status":
        detail = replace(detail, status="closed")
    elif kind == "exchange":
        detail = replace(detail, exchanges=())
    else:
        detail = replace(detail, market_id=Identifier("320"))
    with pytest.raises(StreamError, match="identity"):
        mux(repo_root).snapshot(detail)


def test_wrong_topic_exchange_and_event_fail_closed(repo_root: Path) -> None:
    subject = mux(repo_root)
    subject.snapshot(state(repo_root).detail)
    cases: tuple[tuple[str, dict[str, Any]], ...] = (
        ("realtime:market:318", {"event": "market_batch", "payload": batch()}),
        (topic("318"), {"event": "account_batch", "payload": {}}),
        (topic("318"), {"event": "market_batch", "payload": None}),
    )
    for wrong_topic, payload in cases:
        with pytest.raises(StreamError):
            subject.broadcast(wrong_topic, payload)
    raw = batch()
    raw["books"][0]["exchangeId"] = 37
    with pytest.raises(StreamError):
        subject.broadcast(topic("318"), {"event": "market_batch", "payload": raw})


def test_bounded_shards_never_drop_a_market(repo_root: Path) -> None:
    subject = mux(repo_root)
    assert subject.shards(1) == (("318",), ("319",))
    assert subject.shards() == (("318", "319"),)
    for size in (0, 51, True):
        with pytest.raises(StreamError):
            subject.shards(size)
    for tid, rows in (
        ("wrong", tuple(subject.markets.values())),
        (TID, ()),
        (TID, (subject.markets["318"],) * 2),
    ):
        with pytest.raises(StreamError):
            TournamentMultiplexer(TournamentCatalog("midterm-elections", rows, 1), tid)


def test_explicit_catalog_priority_bootstraps_selected_market_first(repo_root: Path) -> None:
    original = mux(repo_root)
    rows = tuple(original.markets.values())
    prioritized = TournamentMultiplexer(
        TournamentCatalog("midterm-elections", tuple(reversed(rows)), 1), TID
    )
    assert prioritized.shards()[0] == ("319", "318")
    assert set(prioritized.shards()[0]) == set(original.markets)
