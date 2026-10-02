import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.catalog import read_tournament_catalog
from susqali.adapters.susq.http import TournamentEndpoint, tournament_url
from susqali.adapters.susq.readonly import SusqContractError
from susqali.operations.competition_markets import competition_coverage, load_competition_markets


def page(repo_root: Path, start: int, count: int, total: int, cursor: str | None) -> dict[str, Any]:
    template = json.loads((repo_root / "tests/fixtures/susq/tournament_markets.json").read_text())
    rows = []
    for identifier in range(start, start + count):
        row = deepcopy(template["data"][0])
        row["id"] = str(identifier)
        row["exchanges"][0]["id"] = str(identifier + 1000)
        rows.append(row)
    return {
        "data": rows,
        "pagination": {
            "total": total,
            "limit": 100,
            "hasMore": cursor is not None,
            "nextCursor": cursor,
        },
    }


class Reader:
    def __init__(self, pages: list[dict[str, Any]], status: int = 200) -> None:
        self.pages = iter(pages)
        self.status = status
        self.calls: list[str | None] = []

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        assert endpoint is TournamentEndpoint.MARKETS and slug == "midterm-elections"
        assert market_id is None and tournament_id is None
        self.calls.append(cursor)
        return PublicResponse(self.status, json.dumps(next(self.pages)).encode())


def test_full_competition_follows_all_three_pages(repo_root: Path) -> None:
    reader = Reader(
        [
            page(repo_root, 1, 100, 237, "a"),
            page(repo_root, 101, 100, 237, "b"),
            page(repo_root, 201, 37, 237, None),
        ]
    )
    result = read_tournament_catalog(reader, "midterm-elections")
    assert len(result.markets) == 237 and result.pages == 3
    assert reader.calls == [None, "a", "b"]
    assert {m.market_id.value for m in result.markets} == {str(i) for i in range(1, 238)}


@pytest.mark.parametrize("status", [None, 429, 500, 502, 503, 504])
def test_transient_page_failure_retries_same_cursor_without_losing_prior_pages(
    repo_root: Path, status: int | None
) -> None:
    class TransientReader(Reader):
        attempts = 0

        def get(self, *args: Any, **kwargs: Any) -> PublicResponse:
            if kwargs.get("cursor") == "a" and self.attempts < 2:
                self.attempts += 1
                if status is None:
                    raise PublicReadError("network_unavailable")
                return PublicResponse(status, b"private-server-body")
            return super().get(*args, **kwargs)

    reader = TransientReader([page(repo_root, 1, 1, 2, "a"), page(repo_root, 2, 1, 2, None)])
    waits: list[float] = []
    catalog = read_tournament_catalog(reader, "midterm-elections", sleeper=waits.append)
    assert len(catalog.markets) == 2 and reader.calls == [None, "a"]
    assert reader.attempts == 2 and waits == [1.0, 2.0]


@pytest.mark.parametrize("status", [429, 503])
def test_transient_status_retry_exhaustion_is_bounded(repo_root: Path, status: int) -> None:
    reader = Reader([{}, {}, {}, {}], status=status)
    waits: list[float] = []
    with pytest.raises(SusqContractError, match="catalog_unavailable"):
        read_tournament_catalog(reader, "midterm-elections", sleeper=waits.append)
    assert len(reader.calls) == 3 and waits == [1.0, 2.0]


def test_nontransient_read_error_is_not_retried() -> None:
    class InvalidReader:
        def get(self, *args: Any, **kwargs: Any) -> PublicResponse:
            raise PublicReadError("response_too_large")

    with pytest.raises(PublicReadError, match="response_too_large"):
        read_tournament_catalog(InvalidReader(), "midterm-elections", sleeper=lambda _: None)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda x: x[1]["pagination"].update(total=238),
        lambda x: x[1]["pagination"].update(nextCursor="a"),
        lambda x: x[1]["pagination"].update(nextCursor=None),
        lambda x: x[1]["pagination"].update(hasMore=False, nextCursor=None),
        lambda x: x[1].update(data=[]),
        lambda x: x[1]["data"][0].update(id="1"),
        lambda x: x[1]["data"][0]["exchanges"][0].update(id="1001"),
        lambda x: x[2]["pagination"].update(nextCursor="last"),
        lambda x: x[0]["pagination"].update(total=10001),
        lambda x: x[0]["pagination"].update(limit=1),
        lambda x: x[0]["pagination"].update(total=1),
        lambda x: x[0]["pagination"].update(nextCursor="a\nprivate"),
    ],
)
def test_incomplete_or_mutating_catalog_cannot_be_reported_complete(
    repo_root: Path,
    mutate: Callable[[list[dict[str, Any]]], None],
) -> None:
    pages = [
        page(repo_root, 1, 100, 237, "a"),
        page(repo_root, 101, 100, 237, "b"),
        page(repo_root, 201, 37, 237, None),
    ]
    mutate(pages)
    with pytest.raises((SusqContractError, PublicReadError)):
        read_tournament_catalog(Reader(pages), "midterm-elections")


def test_empty_catalog_and_page_budget(repo_root: Path) -> None:
    assert not read_tournament_catalog(
        Reader([page(repo_root, 1, 0, 0, None)]), "midterm-elections"
    ).markets
    pages = [page(repo_root, i, 1, 101, str(i)) for i in range(1, 101)]
    with pytest.raises(SusqContractError, match="page_budget"):
        read_tournament_catalog(Reader(pages), "midterm-elections")
    with pytest.raises(SusqContractError, match="unavailable"):
        read_tournament_catalog(Reader([{}], status=403), "midterm-elections")


@pytest.mark.parametrize("cursor", ["", "x\n", "é", "x" * 2049, 12])
def test_catalog_cursors_are_validated(cursor: Any) -> None:
    with pytest.raises(PublicReadError):
        tournament_url(TournamentEndpoint.MARKETS, "midterm-elections", cursor=cursor)


def test_cursor_is_encoded_and_cannot_change_tournament_or_filters() -> None:
    url = tournament_url(TournamentEndpoint.MARKETS, "midterm-elections", cursor="x&limit=1")
    assert parse_qs(urlsplit(url).query) == {"limit": ["100"], "cursor": ["x&limit=1"]}
    for options in ({"market_id": "318"}, {"tournament_id": "other"}):
        with pytest.raises(PublicReadError):
            tournament_url(TournamentEndpoint.MARKETS, "midterm-elections", **options)


def test_entire_registry_is_watched_without_approving_reference_exceptions(repo_root: Path) -> None:
    watchlist = load_competition_markets()
    assert len(watchlist) == len({m.susq_market_id for m in watchlist}) == 237
    assert len({m.market for m in watchlist if m.market is not None}) == 233
    assert sum(m.market is None for m in watchlist) == 4
    assert len({m.registry_sha256 for m in watchlist}) == 1
    assert (
        sum(m.reference_classification == "eligible_after_rule_checksum" for m in watchlist) == 220
    )
    assert any(m.susq_market_id == "151" for m in watchlist)
    catalog = read_tournament_catalog(Reader([page(repo_root, 1, 1, 1, None)]), "midterm-elections")
    report = competition_coverage(catalog, watchlist)
    assert not report["catalog_matches_registry"]
    assert report["new_market_ids"] == ["1"]
    assert not report["mapping_approved"] and not report["order_submission_available"]
