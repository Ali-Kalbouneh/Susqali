import json
from collections.abc import Sequence
from copy import deepcopy
from decimal import Decimal
from typing import Any

import pytest

from susqali.adapters.public_http import PublicReadError
from susqali.adapters.susq.http import leaderboard_url
from susqali.adapters.susq.leaderboard import parse_leaderboard
from susqali.adapters.susq.readonly import SusqContractError


def board(
    pnls: Sequence[int | str] | None = None,
    *,
    offset: int = 0,
    total: int | None = None,
    my_rank: int | None = 3,
) -> dict[str, Any]:
    pnls = [10, 10, 5] if pnls is None else pnls
    rows = []
    rank = offset + 1
    previous = None
    for index, pnl in enumerate(pnls):
        if pnl != previous:
            rank = offset + index + 1
        rows.append(
            {
                "rank": rank,
                "profileId": f"00000000-0000-0000-0000-{offset + index + 1:012d}",
                "username": "synthetic",
                "pnl": pnl,
                "tradesCount": 1,
                "volume": 10,
                "winRate": None,
                "roi": 0,
            }
        )
        previous = pnl
    return {
        "leaderboard": rows,
        "total": len(pnls) if total is None else total,
        "period": "all",
        "limit": 100,
        "offset": offset,
        "sort": "pnl",
        "myRank": my_rank,
        "season": None,
        "boundGroups": [],
        "activeGroupId": None,
    }


def encoded(data: dict[str, Any]) -> bytes:
    return json.dumps(data).encode()


def test_ties_and_decimal_pnl_preserve_standard_competition_ranking() -> None:
    data = board()
    data["leaderboard"][2]["pnl"] = 0.125
    result = parse_leaderboard(encoded(data))
    assert [s.rank for s in result.standings] == [1, 1, 3]
    assert result.standings[2].pnl == Decimal("0.125")
    data["boundGroups"] = [
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "name": "synthetic",
            "slug": "synthetic",
            "member_count": 3,
        }
    ]
    data["leaderboard"][0]["winRate"] = 50
    assert parse_leaderboard(encoded(data)).my_rank == 3
    assert "synthetic" not in repr(result)


@pytest.mark.parametrize(
    "field,value",
    [
        ("period", "1d"),
        ("sort", "roi"),
        ("season", {"archived": True}),
        ("activeGroupId", "private-group"),
        ("limit", True),
        ("limit", 50),
        ("offset", 1),
        ("total", True),
        ("myRank", 0),
        ("myRank", 4),
        ("boundGroups", {}),
        ("boundGroups", [{}]),
    ],
)
def test_scope_or_rank_mutation_cannot_be_used(field: str, value: Any) -> None:
    data = board()
    data[field] = value
    with pytest.raises(SusqContractError):
        parse_leaderboard(encoded(data))


@pytest.mark.parametrize(
    "field,value",
    [
        ("rank", 2),
        ("profileId", "bad"),
        ("username", False),
        ("pnl", "1"),
        ("pnl", True),
        ("volume", -1),
        ("tradesCount", 0),
        ("winRate", 101),
        ("roi", -501),
        ("rank", False),
    ],
)
def test_bad_entry_is_rejected(field: str, value: Any) -> None:
    data = board()
    data["leaderboard"][0][field] = value
    with pytest.raises(SusqContractError):
        parse_leaderboard(encoded(data))


@pytest.mark.parametrize("fault", ["duplicate", "increasing", "wrong_tie", "unknown", "incomplete"])
def test_inconsistent_rows_fail_closed(fault: str) -> None:
    data = deepcopy(board())
    if fault == "duplicate":
        data["leaderboard"][1]["profileId"] = data["leaderboard"][0]["profileId"]
    elif fault == "increasing":
        data["leaderboard"][2]["pnl"] = 11
    elif fault == "wrong_tie":
        data["leaderboard"][1]["rank"] = 2
    elif fault == "unknown":
        data["leaderboard"][0]["token"] = "private"
    else:
        data["leaderboard"].pop()
    with pytest.raises(SusqContractError):
        parse_leaderboard(encoded(data))


@pytest.mark.parametrize(
    "slug,offset",
    [
        ("bad/slug", 0),
        ("midterm-elections", True),
        ("midterm-elections", -1),
        ("midterm-elections", 1000001),
    ],
)
def test_only_scoped_bounded_get_urls_are_allowed(slug: str, offset: Any) -> None:
    with pytest.raises(PublicReadError):
        leaderboard_url(slug, offset=offset)


def test_leaderboard_url_cannot_default_to_global_or_daily_standings() -> None:
    assert leaderboard_url("midterm-elections", offset=200) == (
        "https://sig.thesuper.market/api/v1/tournaments/midterm-elections/leaderboard"
        "?period=all&sort=pnl&limit=100&offset=200"
    )
