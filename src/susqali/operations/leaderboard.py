"""Read-only rank/gap monitoring. Never changes a financial policy."""

import hashlib
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Context, Decimal, localcontext
from pathlib import Path
from typing import Protocol

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.leaderboard import LeaderboardPage, parse_leaderboard
from susqali.adapters.susq.readonly import SusqContractError, classify_http_status
from susqali.domain.values import utc
from susqali.operations.config import ConfigurationError, _read, _table
from susqali.storage.source import exact_json


class LeaderboardReader(Protocol):
    def get_leaderboard(self, slug: str, *, offset: int = 0) -> PublicResponse: ...


@dataclass(frozen=True, slots=True)
class CompetitionMonitorConfig:
    trading_closes_at: datetime
    maximum_observation_seconds: int
    poll_interval_seconds: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "trading_closes_at", utc(self.trading_closes_at))
        if (
            type(self.maximum_observation_seconds) is not int
            or not 1 <= self.maximum_observation_seconds <= 30
            or type(self.poll_interval_seconds) is not int
            or not 60 <= self.poll_interval_seconds <= 3600
        ):
            raise ConfigurationError("competition_monitor_config_invalid")


def load_monitor_config(path: Path = Path("config/competition.toml")) -> CompetitionMonitorConfig:
    data = _table(
        _read(path),
        {
            "schema_version",
            "tournament_slug",
            "trading_closes_at",
            "maximum_observation_seconds",
            "poll_interval_seconds",
        },
    )
    try:
        if (
            type(data["schema_version"]) is not int
            or data["schema_version"] != 1
            or data["tournament_slug"] != "midterm-elections"
            or not isinstance(data["trading_closes_at"], str)
            or type(data["maximum_observation_seconds"]) is not int
            or not 1 <= data["maximum_observation_seconds"] <= 30
            or type(data["poll_interval_seconds"]) is not int
            or not 60 <= data["poll_interval_seconds"] <= 3600
        ):
            raise ValueError
        return CompetitionMonitorConfig(
            utc(datetime.fromisoformat(data["trading_closes_at"])),
            data["maximum_observation_seconds"],
            data["poll_interval_seconds"],
        )
    except ValueError:
        raise ConfigurationError("competition_monitor_config_invalid") from None


def _page(reader: LeaderboardReader, offset: int) -> tuple[LeaderboardPage, bytes]:
    response = reader.get_leaderboard("midterm-elections", offset=offset)
    if response.status != 200:
        raise SusqContractError("leaderboard_" + classify_http_status(response.status).value)
    return parse_leaderboard(response.body, offset=offset), response.body


def observe_leaderboard(
    reader: LeaderboardReader,
    config: CompetitionMonitorConfig,
    *,
    clock: Callable[[], datetime],
    directory: Path,
) -> dict[str, object]:
    started = utc(clock())
    first, raw = _page(reader, 0)
    pages = [raw.decode("utf-8")]
    own_page = first
    if first.my_rank is not None and first.my_rank > 100:
        own_page, raw = _page(reader, ((first.my_rank - 1) // 100) * 100)
        pages.append(raw.decode("utf-8"))
        if (
            own_page.total != first.total
            or own_page.my_rank != first.my_rank
            or own_page.standings[0].pnl > first.standings[-1].pnl
        ):
            raise SusqContractError("leaderboard_changed_between_reads")
    captured = utc(clock())
    if (
        not timedelta(0)
        <= captured - started
        <= timedelta(seconds=config.maximum_observation_seconds)
    ):
        raise SusqContractError("leaderboard_observation_stale")
    matching = [s.pnl for s in own_page.standings if s.rank == first.my_rank]
    if first.my_rank is not None and not matching:
        raise SusqContractError("leaderboard_own_rank_missing")
    own_pnl = matching[0] if matching else None
    leader = first.standings[0].pnl if first.standings else None
    # Third row captures the prize cutoff even when ranks skip because of ties.
    cutoff = first.standings[2].pnl if len(first.standings) >= 3 else None

    def amount(value: Decimal | None) -> str | None:
        return None if value is None else str(value)

    with localcontext(Context(prec=80)):
        result: dict[str, object] = {
            "event": "leaderboard_observed",
            "tournament_slug": "midterm-elections",
            "period": "all",
            "ranking_basis": "current_pnl",
            "observed_at": captured.isoformat(),
            "participants_ranked": first.total,
            "my_rank": first.my_rank,
            "my_rank_pnl": amount(own_pnl),
            "leader_pnl": amount(leader),
            "third_place_cutoff_pnl": amount(cutoff),
            "pnl_gap_to_first": amount(leader - own_pnl)
            if leader is not None and own_pnl is not None
            else None,
            "pnl_gap_to_prize_cutoff": amount(cutoff - own_pnl)
            if cutoff is not None and own_pnl is not None
            else None,
            "trading_closes_at": config.trading_closes_at.isoformat(),
            "time_remaining_seconds": max(
                0, int((config.trading_closes_at - captured).total_seconds())
            ),
            "source_timestamp_available": False,
            "atomic_snapshot_available": False,
            "final_rank_projection_available": False,
            "risk_sizing_enabled": False,
            "order_submission_available": False,
        }
    record = {
        "schema_version": 1,
        "started_at": started.isoformat(),
        "report": result,
        "pages": pages,
    }
    result["record_sha256"] = _record(directory, exact_json(record).encode())
    return result


def _record(directory: Path, payload: bytes) -> str:
    """Private immutable evidence; never replace a conflicting recording."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise SusqContractError("leaderboard_record_directory_not_private")
    digest = hashlib.sha256(payload).hexdigest()
    target = directory / f"{digest}.json"
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
            temporary = Path(output.name)
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(temporary, target)
        except FileExistsError:
            if (
                target.is_symlink()
                or target.read_bytes() != payload
                or target.stat().st_mode & 0o077
            ):
                raise SusqContractError("leaderboard_record_conflict") from None
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return digest
