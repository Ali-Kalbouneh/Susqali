import json
from pathlib import Path

import pytest

from susqali.adapters.kalshi.multiplex import KalshiBookMultiplexer
from susqali.adapters.kalshi.orderbook import KalshiBookError
from susqali.domain.values import Identifier

FIRST = Identifier("FED-23DEC-T3.00")
SECOND = Identifier("FED-23DEC-T4.00")


def frame(repo_root: Path, *, snapshot: bool, sequence: int, ticker: Identifier) -> str:
    name = "orderbook_snapshot" if snapshot else "orderbook_delta"
    value = json.loads((repo_root / "tests/fixtures/kalshi" / f"{name}.json").read_bytes())
    value["seq"] = sequence
    value["msg"]["market_ticker"] = ticker.value
    value["msg"]["market_id"] = "first" if ticker == FIRST else "second"
    return json.dumps(value)


def test_interleaved_deltas_share_subscription_cursor_without_mixing_depth(repo_root: Path) -> None:
    subject = KalshiBookMultiplexer((FIRST, SECOND))
    subject.accept(frame(repo_root, snapshot=True, sequence=2, ticker=FIRST), snapshot=True)
    subject.accept(frame(repo_root, snapshot=True, sequence=3, ticker=SECOND), snapshot=True)
    first = subject.accept(
        frame(repo_root, snapshot=False, sequence=4, ticker=FIRST), snapshot=False
    )
    assert first.best_quote().yes_bid_size == 279
    assert subject.books[SECOND].best_quote().yes_bid_size == 333
    second = subject.accept(
        frame(repo_root, snapshot=False, sequence=5, ticker=SECOND), snapshot=False
    )
    assert second.best_quote().yes_bid_size == 279
    assert subject.books[FIRST] == first


@pytest.mark.parametrize("fault", ["gap", "duplicate", "sid", "scope", "identity", "unsnapshotted"])
def test_any_fault_invalidates_entire_subscription(repo_root: Path, fault: str) -> None:
    subject = KalshiBookMultiplexer((FIRST, SECOND))
    subject.accept(frame(repo_root, snapshot=True, sequence=2, ticker=FIRST), snapshot=True)
    value = json.loads(frame(repo_root, snapshot=False, sequence=3, ticker=FIRST))
    if fault == "gap":
        value["seq"] = 4
    elif fault == "duplicate":
        value["seq"] = 2
    elif fault == "sid":
        value["sid"] = 999
    elif fault == "scope":
        value["msg"]["market_ticker"] = "OTHER"
    elif fault == "identity":
        value["msg"]["market_id"] = "changed"
    else:
        value["msg"]["market_ticker"] = SECOND.value
    with pytest.raises(KalshiBookError):
        subject.accept(json.dumps(value), snapshot=False)
    assert subject.failed and not subject.books
    with pytest.raises(KalshiBookError):
        subject.accept(frame(repo_root, snapshot=True, sequence=4, ticker=FIRST), snapshot=True)


@pytest.mark.parametrize("scope", [(), (FIRST, FIRST), (FIRST,) * 51])
def test_invalid_subscription_scope(scope: tuple[Identifier, ...]) -> None:
    with pytest.raises(KalshiBookError):
        KalshiBookMultiplexer(scope)
