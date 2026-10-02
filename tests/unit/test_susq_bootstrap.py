from dataclasses import replace
from pathlib import Path

import pytest

from susqali.adapters.streaming import StreamError
from susqali.adapters.susq.bootstrap import BootstrapWindow
from tests.unit.test_susq_stream import TID, batch, state


def test_contiguous_buffer_uses_start_revision_and_never_rolls_back_newer_rest_book(
    repo_root: Path,
) -> None:
    before = state(repo_root)
    window = BootstrapWindow(5)
    first = batch()
    second = batch()
    second["delivery"] = {"revision": 7, "previousRevision": 6}
    second["books"][0]["asOf"]["sequence"] = 12
    window.capture({"event": "market_batch", "payload": first}, wire_bytes=100)
    window.capture({"event": "market_batch", "payload": second}, wire_bytes=100)
    result = window.replay(replace(before, revision=7))
    assert result is not None and result.revision == 7 and not result.resync_required
    assert result.detail.exchanges[0].as_of is not None
    assert result.detail.exchanges[0].as_of.sequence == 12
    newer = before.accept_batch(second)
    result = window.replay(newer)
    assert result is not None and result.detail == newer.detail


@pytest.mark.parametrize(
    "fault", ["gap", "compact", "dirty", "settled", "expiry", "trade", "event"]
)
def test_window_cannot_clear_gaps_or_dirty_expiry_settlement_hints(
    repo_root: Path, fault: str
) -> None:
    window = BootstrapWindow(5)
    raw = batch()
    if fault == "gap":
        raw["delivery"] = {"revision": 9, "previousRevision": 8}
    elif fault == "compact":
        raw["resyncRequired"] = True
    elif fault == "dirty":
        raw["bookDirty"] = [{"marketId": 318, "tournamentId": TID}]
    elif fault == "settled":
        raw["marketSettled"] = [{"marketId": 318, "tournamentId": TID}]
    elif fault == "expiry":
        raw["books"][0]["nextExpiryAt"] = "2026-10-01T12:01:00Z"
    elif fault == "trade":
        raw["trades"] = [{"sequence": None, "marketId": 318, "tournamentId": TID}]
    window.capture(
        {"event": "book_dirty" if fault == "event" else "market_batch", "payload": raw},
        wire_bytes=100,
    )
    window.capture({"event": "market_batch", "payload": batch()}, wire_bytes=100)
    # A later observed revision cannot conceal a gap relative to the start.
    assert window.replay(replace(state(repo_root), revision=100)) is None


@pytest.mark.parametrize("bound", ["count", "bytes"])
def test_buffer_overflow_discards_packets_and_remains_closed(repo_root: Path, bound: str) -> None:
    window = BootstrapWindow(None)
    if bound == "count":
        for _ in range(65):
            window.capture({"event": "market_batch", "payload": batch()}, wire_bytes=1)
    else:
        window.capture({"event": "market_batch", "payload": batch()}, wire_bytes=262145)
    window.capture({"event": "market_batch", "payload": batch()}, wire_bytes=1)
    assert window.overflow and window.packets == [] and window.size == 0
    assert window.replay(state(repo_root)) is None
    assert BootstrapWindow(None).replay(state(repo_root)) is None


def test_buffered_schema_and_identity_are_validated_against_rest(repo_root: Path) -> None:
    window = BootstrapWindow(None)
    raw = batch()
    raw["books"][0]["exchangeId"] = 999
    window.capture({"event": "market_batch", "payload": raw}, wire_bytes=100)
    with pytest.raises(StreamError, match="unexpected_stream_exchange"):
        window.replay(state(repo_root))


def test_missing_buffered_payload_cannot_initialize(repo_root: Path) -> None:
    window = BootstrapWindow(None)
    window.capture({"event": "market_batch", "payload": None}, wire_bytes=100)
    assert window.replay(state(repo_root)) is None


def test_first_unknown_cursor_needs_full_books_not_only_trade_batches(repo_root: Path) -> None:
    raw = batch()
    raw["books"] = []
    initial = BootstrapWindow(None)
    initial.capture({"event": "market_batch", "payload": raw}, wire_bytes=100)
    assert initial.replay(state(repo_root)) is None
    known = BootstrapWindow(5)
    known.capture({"event": "market_batch", "payload": raw}, wire_bytes=100)
    assert known.replay(state(repo_root)) is not None
