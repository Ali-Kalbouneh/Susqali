"""Strict current tournament P&L standings; no account or trading authority."""

import re
from dataclasses import dataclass
from decimal import Decimal

from susqali.adapters.susq.readonly import SusqContractError, _decimal, _load, _obj, _text


def _integer(value: object, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= 1_000_000:
        raise SusqContractError("leaderboard_integer_invalid")
    return value


def _uuid(value: object) -> str:
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", value) is None
    ):
        raise SusqContractError("leaderboard_identity_invalid")
    return value


@dataclass(frozen=True, slots=True, repr=False)
class Standing:
    rank: int
    pnl: Decimal


@dataclass(frozen=True, slots=True, repr=False)
class LeaderboardPage:
    standings: tuple[Standing, ...]
    total: int
    offset: int
    my_rank: int | None


def parse_leaderboard(raw: bytes, *, offset: int = 0) -> LeaderboardPage:
    data = _obj(_load(raw))
    if (
        set(data)
        != {
            "leaderboard",
            "total",
            "period",
            "limit",
            "offset",
            "sort",
            "myRank",
            "season",
            "boundGroups",
            "activeGroupId",
        }
        or data["period"] != "all"
        or data["sort"] != "pnl"
        or type(data["limit"]) is not int
        or data["limit"] != 100
        or _integer(data["offset"]) != offset
        or data["season"] is not None
        or data["activeGroupId"] is not None
    ):
        raise SusqContractError("leaderboard_scope_invalid")
    total = _integer(data["total"])
    my_rank = None if data["myRank"] is None else _integer(data["myRank"], 1)
    if my_rank is not None and my_rank > total:
        raise SusqContractError("leaderboard_rank_invalid")
    groups = data["boundGroups"]
    if not isinstance(groups, list) or len(groups) > 1000:
        raise SusqContractError("leaderboard_groups_invalid")
    for group in groups:
        item = _obj(group)
        if set(item) != {"id", "name", "slug", "member_count"}:
            raise SusqContractError("leaderboard_groups_invalid")
        _uuid(item["id"])
        _text(item["name"])
        _text(item["slug"])
        _integer(item["member_count"])
    rows = data["leaderboard"]
    if not isinstance(rows, list) or len(rows) != min(100, max(0, total - offset)):
        raise SusqContractError("leaderboard_page_incomplete")
    standings: list[Standing] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        item = _obj(row)
        if set(item) != {
            "rank",
            "profileId",
            "username",
            "pnl",
            "tradesCount",
            "volume",
            "winRate",
            "roi",
        }:
            raise SusqContractError("leaderboard_entry_invalid")
        identity = _uuid(item["profileId"])
        if identity in seen:
            raise SusqContractError("leaderboard_duplicate_identity")
        seen.add(identity)
        _text(item["username"], nullable=True)
        _integer(item["tradesCount"], 1)
        _decimal(item["volume"], nonnegative=True)
        if item["winRate"] is not None and not 0 <= _decimal(item["winRate"]) <= 100:
            raise SusqContractError("leaderboard_win_rate_invalid")
        if not -500 <= _decimal(item["roi"]) <= 500:
            raise SusqContractError("leaderboard_roi_invalid")
        standing = Standing(_integer(item["rank"], 1), _decimal(item["pnl"]))
        if index == 0:
            if not 1 <= standing.rank <= offset + 1 or (offset == 0 and standing.rank != 1):
                raise SusqContractError("leaderboard_order_invalid")
        else:
            previous = standings[-1]
            expected = previous.rank if standing.pnl == previous.pnl else offset + index + 1
            if standing.pnl > previous.pnl or standing.rank != expected:
                raise SusqContractError("leaderboard_order_invalid")
        standings.append(standing)
    return LeaderboardPage(tuple(standings), total, offset, my_rank)
