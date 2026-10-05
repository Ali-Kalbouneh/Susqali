import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from susqali.adapters.streaming import StreamResult
from susqali.app.capture import capture_live
from susqali.app.captured_shadow import replay_captured
from susqali.app.cli import main
from susqali.operations.research_config import load_research_config
from susqali.operations.secrets import ApiCredential
from susqali.storage.live import JournalError, JournalSink, LiveJournal
from tests.integration.test_financial_pipeline import NOW
from tests.integration.test_live_journal import event
from tests.unit.test_stream_auth import pem


def fake_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    private = pem(ed25519.Ed25519PrivateKey.generate())
    monkeypatch.setattr(
        "susqali.app.capture.load_aws_secret_text",
        lambda **kwargs: private if kwargs["field_name"] == "Kalshi_API_PRIVATE_KEY" else "test-id",
    )
    monkeypatch.setattr(
        "susqali.app.capture.load_aws_api_credential", lambda **_: ApiCredential("test-credential")
    )

    async def feed(*_: Any, **kwargs: Any) -> StreamResult:
        quote = event().quote
        assert quote is not None
        quote = replace(quote, market=kwargs["market"])
        kwargs["on_quote"](quote, "snapshot")
        kwargs["on_invalidate"]()
        return StreamResult("synthetic", 1, 1, 1, 0, 0, 0, (quote,), None)

    for name in ("run_kalshi_stream", "run_susq_stream", "probe_polymarket_stream"):
        monkeypatch.setattr(f"susqali.app.capture.{name}", feed)


@pytest.mark.parametrize("market_ids", [("318",), ("318", "319", "197", "198", "199", "200")])
def test_whole_competition_cli_passes_fresh_catalog_and_pinned_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    market_ids: tuple[str, ...],
) -> None:
    fake_feeds(monkeypatch)
    catalog = object()
    watched = object()
    monkeypatch.setenv("SUSQALI_RELEASE_REVISION", "a" * 40)
    monkeypatch.setattr("susqali.app.capture.read_tournament_catalog", lambda *args: catalog)
    monkeypatch.setattr("susqali.app.capture.tournament_identity", lambda *args: "tournament")
    monkeypatch.setattr("susqali.app.capture.load_competition_markets", lambda: watched)

    async def connected(*args: Any, **kwargs: Any) -> dict[str, object]:
        assert args[2] is watched and args[4] is catalog
        assert tuple(row.susq_market_id for row in args[3]) == market_ids
        assert args[5] == "tournament"
        assert kwargs["code_revision"] == "a" * 40
        return {"event": "competition_capture_completed", "order_submission_available": False}

    monkeypatch.setattr("susqali.app.capture.capture_competition_connected", connected)
    assert (
        main(
            [
                "capture-live",
                "--whole-competition",
                "--continuous",
                "--duration",
                "1",
                "--directory",
                str(tmp_path),
                *(
                    argument
                    for identifier in market_ids
                    for argument in ("--market-id", identifier)
                ),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["order_submission_available"] is False
    assert main(["capture-live", "--whole-competition", "--duration", "1"]) == 2
    capsys.readouterr()


def test_segmented_capture_backups_and_blocked_shadow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_feeds(monkeypatch)
    assert main(["capture-live", "--duration", "61", "--directory", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["segments"]) == 2
    assert result["shadow_ready"] is False and result["order_submission_available"] is False
    for segment in result["segments"]:
        assert segment["replay_identical"] and segment["shadow_decisions"] == 3
        path = tmp_path / f"capture-{segment['segment']}.sqlite3"
        assert main(["verify-journal", str(path)]) == 0
        capsys.readouterr()
        assert main(["replay-capture", str(path)]) == 0
        assert (
            json.loads(capsys.readouterr().out)["result_sha256"] == segment["blocked_shadow_sha256"]
        )
        replay = replay_captured(
            LiveJournal(path).events(), load_research_config(Path("config/research.toml"))
        )
        assert {d.reason for d in replay.decisions} == {"mapping_unapproved"}
        assert replay.orders_submitted == 0 and replay.cash == 100000


def test_capture_rejects_inputs_before_secret_reads_and_redacts_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(**_: Any) -> str:
        raise AssertionError("credentials should not be read")

    monkeypatch.setattr("susqali.app.capture.load_aws_secret_text", forbidden)
    assert main(["capture-live", "--duration", "0"]) == 2
    capsys.readouterr()
    assert main(["verify-journal", str(tmp_path / "missing")]) == 2
    assert not (tmp_path / "missing").exists()
    capsys.readouterr()
    monkeypatch.setenv("BOT_MODE", "live")
    assert main(["capture-live"]) == 2
    capsys.readouterr()
    monkeypatch.delenv("BOT_MODE")
    fake_feeds(monkeypatch)

    def disk_failed(*_: Any) -> None:
        raise JournalError("sensitive error fixture")

    monkeypatch.setattr(JournalSink, "quote", disk_failed)
    assert main(["capture-live", "--duration", "1", "--directory", str(tmp_path)]) == 2
    assert "sensitive error fixture" not in capsys.readouterr().out
    assert not list(tmp_path.glob("backup-*"))


def test_storage_failure_cancels_all_active_feeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_feeds(monkeypatch)
    cancelled: list[str] = []

    async def fail(*_: Any, **__: Any) -> StreamResult:
        await asyncio.sleep(0)
        raise JournalError("write_failed")

    async def wait(*_: Any, **__: Any) -> StreamResult:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append("closed")
        raise AssertionError("unreachable")

    monkeypatch.setattr("susqali.app.capture.run_kalshi_stream", fail)
    monkeypatch.setattr("susqali.app.capture.run_susq_stream", wait)
    monkeypatch.setattr("susqali.app.capture.probe_polymarket_stream", wait)
    with pytest.raises(ExceptionGroup):
        asyncio.run(
            capture_live(
                directory=tmp_path,
                duration_seconds=1,
                secret_name="test",
                profile="test",
                region="us-east-2",
            )
        )
    assert cancelled == ["closed", "closed"]


def test_multi_market_capture_isolated_identity_and_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_feeds(monkeypatch)
    assert (
        main(
            [
                "capture-live",
                "--duration",
                "1",
                "--directory",
                str(tmp_path),
                "--market-id",
                "318",
                "--market-id",
                "319",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert len(result["capture_markets"]) == 2
    assert result["segments"][0]["shadow_decisions"] == 6
    assert len(result["segments"][0]["streams"]) == 6


def test_periodic_evaluation_preserves_future_source_clock_without_faking_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_feeds(monkeypatch)
    monkeypatch.setattr("susqali.app.capture.utc_now", lambda: NOW + timedelta(seconds=1))

    async def feed(*_: Any, **kwargs: Any) -> StreamResult:
        original = event().quote
        assert original is not None
        quote = replace(original, event_timestamp=NOW + timedelta(milliseconds=20))
        assert not quote.is_fresh(NOW, 5000)
        kwargs["on_quote"](quote, "snapshot")
        await asyncio.sleep(1.1)
        kwargs["on_invalidate"]()
        return StreamResult("synthetic", 1, 1, 1, 0, 0, 0, (quote,), None)

    for name in ("run_kalshi_stream", "run_susq_stream", "probe_polymarket_stream"):
        monkeypatch.setattr(f"susqali.app.capture.{name}", feed)
    result = asyncio.run(
        capture_live(
            directory=tmp_path,
            duration_seconds=1,
            secret_name="test",
            profile="test",
            region="us-east-2",
        )
    )
    assert result["shadow_ready"] is False
    saved = LiveJournal(next(tmp_path.glob("capture-*.sqlite3"))).events()
    periodic = next(e for e in saved if e.kind == "evaluate" and e.at >= NOW + timedelta(seconds=1))
    quotes = [e.quote for e in saved if e.quote]
    assert quotes and all(q.event_timestamp == NOW + timedelta(milliseconds=20) for q in quotes)
    assert all(q.received_timestamp == NOW and q.is_fresh(periodic.at, 5000) for q in quotes)
