import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.readonly import SusqContractError
from susqali.operations.config import ConfigurationError
from susqali.operations.leaderboard import _record, load_monitor_config, observe_leaderboard
from tests.unit.test_leaderboard import board, encoded

NOW = datetime(2026, 10, 1, 18, tzinfo=UTC)


class Reader:
    def __init__(self, pages: list[dict[str, Any]], status: int = 200) -> None:
        self.pages = iter(pages)
        self.status = status
        self.calls: list[int] = []

    def get_leaderboard(self, slug: str, *, offset: int = 0) -> PublicResponse:
        assert slug == "midterm-elections"
        self.calls.append(offset)
        return PublicResponse(self.status, encoded(next(self.pages)))


def clock() -> Iterator[datetime]:
    return iter((NOW, NOW + timedelta(seconds=1)))


def test_monitor_reports_tie_aware_gaps_and_records_private_replay_input(tmp_path: Path) -> None:
    directory = tmp_path / "private"
    times = clock()
    report = observe_leaderboard(
        Reader([board()]), load_monitor_config(), clock=times.__next__, directory=directory
    )
    assert report["my_rank"] == 3 and report["pnl_gap_to_first"] == "5"
    assert report["pnl_gap_to_prize_cutoff"] == "0"
    assert report["risk_sizing_enabled"] is False
    assert report["order_submission_available"] is False
    assert report["source_timestamp_available"] is False
    path = directory / f"{report['record_sha256']}.json"
    payload = path.read_bytes()
    assert hashlib.sha256(payload).hexdigest() == report["record_sha256"]
    assert path.stat().st_mode & 0o077 == 0 and directory.stat().st_mode & 0o077 == 0
    assert "profileId" not in json.dumps(report) and "synthetic" not in json.dumps(report)
    saved = json.loads(payload)
    times = iter(
        (
            datetime.fromisoformat(saved["started_at"]),
            datetime.fromisoformat(saved["report"]["observed_at"]),
        )
    )
    replay = observe_leaderboard(
        Reader([json.loads(p) for p in saved["pages"]]),
        load_monitor_config(),
        clock=times.__next__,
        directory=directory,
    )
    assert replay == report


def test_second_page_uses_reported_rank_and_rejects_changing_board(tmp_path: Path) -> None:
    first = board(list(range(200, 100, -1)), total=101, my_rank=101)
    second = board([50], offset=100, total=101, my_rank=101)
    reader = Reader([first, second])
    times = clock()
    report = observe_leaderboard(
        reader, load_monitor_config(), clock=times.__next__, directory=tmp_path / "success"
    )
    assert reader.calls == [0, 100] and report["my_rank_pnl"] == "50"
    assert report["pnl_gap_to_first"] == "150"
    for field, value in (("total", 102), ("myRank", None)):
        changed = dict(second)
        changed[field] = value
        if field == "total":
            changed = board([50, 49], offset=100, total=102, my_rank=101)
        times = clock()
        with pytest.raises(SusqContractError, match="changed_between"):
            observe_leaderboard(
                Reader([first, changed]),
                load_monitor_config(),
                clock=times.__next__,
                directory=tmp_path / "failed",
            )
    assert not (tmp_path / "failed").exists()


@pytest.mark.parametrize("pnls", [[], [10]])
def test_unranked_or_small_board_does_not_invent_account_pnl_or_prize_gap(
    tmp_path: Path, pnls: list[int]
) -> None:
    times = clock()
    report = observe_leaderboard(
        Reader([board(pnls, my_rank=None)]),
        load_monitor_config(),
        clock=times.__next__,
        directory=tmp_path / "private",
    )
    assert report["my_rank"] is None and report["my_rank_pnl"] is None
    assert report["pnl_gap_to_prize_cutoff"] is None


@pytest.mark.parametrize("seconds", [-1, 31])
def test_slow_or_reversed_clock_cannot_publish_usable_observation(
    tmp_path: Path, seconds: int
) -> None:
    times = iter((NOW, NOW + timedelta(seconds=seconds)))
    with pytest.raises(SusqContractError, match="stale"):
        observe_leaderboard(
            Reader([board()]),
            load_monitor_config(),
            clock=times.__next__,
            directory=tmp_path / "failed",
        )
    assert not (tmp_path / "failed").exists()


@pytest.mark.parametrize("status", [401, 403, 409, 429, 503])
def test_unavailable_standings_are_not_replaced_with_zero_or_old_data(
    tmp_path: Path, status: int
) -> None:
    with pytest.raises(SusqContractError):
        observe_leaderboard(
            Reader([{}], status),
            load_monitor_config(),
            clock=lambda: NOW,
            directory=tmp_path / "failed",
        )
    assert not (tmp_path / "failed").exists()


@pytest.mark.parametrize(
    "old,new",
    [
        ('tournament_slug = "midterm-elections"', 'tournament_slug = "other"'),
        (
            'trading_closes_at = "2026-11-04T17:00:00+00:00"',
            'trading_closes_at = "2026-11-04T17:00:00"',
        ),
        ("maximum_observation_seconds = 30", "maximum_observation_seconds = true"),
        ("poll_interval_seconds = 300", "poll_interval_seconds = 1"),
    ],
)
def test_monitor_policy_rejects_invalid_scope_or_unsafe_polling(
    tmp_path: Path, old: str, new: str
) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(Path("config/competition.toml").read_text().replace(old, new))
    with pytest.raises(ConfigurationError):
        load_monitor_config(path)


def test_recording_never_overwrites_conflict_or_writes_public_directory(tmp_path: Path) -> None:
    private = tmp_path / "private"
    digest = _record(private, b"synthetic")
    (private / f"{digest}.json").write_bytes(b"changed")
    with pytest.raises(SusqContractError, match="conflict"):
        _record(private, b"synthetic")
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    with pytest.raises(SusqContractError, match="not_private"):
        _record(public, b"synthetic")
