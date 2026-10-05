import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest

from susqali.adapters.kalshi.orderbook import KalshiOrderBook
from susqali.adapters.polymarket.book import parse_book
from susqali.adapters.susq.readonly import parse_tournament_market_detail
from susqali.domain.values import Identifier
from susqali.storage.live import JournalError
from susqali.storage.source import SourceJournal, exact_json, sanitized_body
from tests.integration.test_live_journal import event


def fixture(repo_root: Path, venue: str, name: str) -> str:
    return (repo_root / f"tests/fixtures/{venue}/{name}.json").read_text()


def test_snapshot_request_id_survives_raw_capture_and_replay(
    repo_root: Path, tmp_path: Path
) -> None:
    raw = json.loads(fixture(repo_root, "kalshi", "orderbook_snapshot"))
    raw["id"] = 2
    journal = SourceJournal(tmp_path / "source.sqlite3")
    journal.append("kalshi_snapshot", json.dumps(raw), event().at, event().market, 1)
    saved = str(journal.records()[0]["body"])
    assert json.loads(saved)["id"] == 2
    assert KalshiOrderBook.from_snapshot(saved) == KalshiOrderBook.from_snapshot(json.dumps(raw))
    raw["id"] = "private-credential"
    with pytest.raises(JournalError):
        journal.append("kalshi_snapshot", json.dumps(raw), event().at, event().market, 1)
    assert journal.verify()[0] == 1


def test_sanitized_susq_replays_identically_without_creator_identity(repo_root: Path) -> None:
    raw = fixture(repo_root, "susq", "tournament_market_detail")
    parsed = json.loads(raw)
    parsed["creator"] = {"id": "private-user", "username": "private-name"}
    cleaned = sanitized_body("susq_rest", json.dumps(parsed))
    assert "private-user" not in cleaned and "private-name" not in cleaned
    assert parse_tournament_market_detail(cleaned) == parse_tournament_market_detail(raw)
    assert '"quantity":12.5' in cleaned
    assert exact_json(Decimal("0.123456789012345678")) == "0.123456789012345678"
    with pytest.raises(JournalError, match="number_invalid"):
        exact_json(Decimal("NaN"))
    with pytest.raises(JournalError, match="value_invalid"):
        exact_json(0.1)


def test_public_rest_book_source_roundtrip_excludes_websocket_and_auth_fields(
    repo_root: Path, tmp_path: Path
) -> None:
    raw = fixture(repo_root, "polymarket", "book_snapshot")
    journal = SourceJournal(tmp_path / "source.sqlite3")
    journal.append("polymarket_rest", raw, event().at, event().market, 1)
    assert parse_book(
        str(journal.records()[0]["body"]), expected_token_id=Identifier("yes-token-123")
    ) == parse_book(raw, expected_token_id=Identifier("yes-token-123"))
    assert SourceJournal(journal.path).verify() == journal.verify()
    for field, value in [("event_type", "book"), ("Authorization", "synthetic-private")]:
        with pytest.raises(JournalError):
            sanitized_body("polymarket_rest", json.dumps({**json.loads(raw), field: value}))


@pytest.mark.parametrize("kind", ["price_change", "best_bid_ask"])
def test_depth_hint_source_retains_exact_public_fields_and_rejects_private_fields(
    tmp_path: Path, kind: str
) -> None:
    body: dict[str, object] = {
        "event_type": kind,
        "market": "0x" + "a" * 64,
        "timestamp": "1790712000000",
    }
    change = {"asset_id": "123", "best_bid": "0.42", "best_ask": "0.46"}
    if kind == "price_change":
        body["price_changes"] = [
            {**change, "price": "0.42", "size": "12.5", "side": "BUY", "hash": "public"}
        ]
    else:
        body.update(change)
    journal = SourceJournal(tmp_path / "source.sqlite3")
    journal.append("polymarket_hint", json.dumps(body), event().at, event().market, 1)
    assert json.loads(str(journal.records()[0]["body"])) == body
    assert SourceJournal(journal.path).verify() == journal.verify()
    body["Authorization"] = "synthetic-private"
    with pytest.raises(JournalError):
        sanitized_body("polymarket_hint", json.dumps(body))


@pytest.mark.parametrize(
    "mutation",
    [
        {"timestamp": "invalid"},
        {"market": "private"},
        {"market": "0x" + "z" * 64},
        {"event_type": "order"},
        {"price_changes": []},
        {"price_changes": [{"asset_id": "123", "owner": "private"}]},
        {"price_changes": [{"asset_id": "private"}]},
        {"price_changes": [{"asset_id": "123", "size": "-1"}]},
        {"price_changes": [{"asset_id": "123", "price": "2"}]},
        {"price_changes": [{"asset_id": "123", "side": "private"}]},
        {"price_changes": [{"asset_id": "123", "hash": 1}]},
    ],
)
def test_invalid_depth_hint_source_is_never_accepted(mutation: dict[str, object]) -> None:
    body = {
        "event_type": "price_change",
        "market": "0x" + "a" * 64,
        "timestamp": "1790712000000",
        "price_changes": [{"asset_id": "123"}],
        **mutation,
    }
    with pytest.raises((ValueError, JournalError)):
        sanitized_body("polymarket_hint", json.dumps(body))


def test_three_venue_source_bodies_replay_with_original_clocks(
    repo_root: Path, tmp_path: Path
) -> None:
    journal = SourceJournal(tmp_path / "source.sqlite3")
    k = fixture(repo_root, "kalshi", "orderbook_snapshot")
    delta = fixture(repo_root, "kalshi", "orderbook_delta")
    p = json.loads(fixture(repo_root, "polymarket", "book_snapshot"))
    p["event_type"] = "book"
    s = fixture(repo_root, "susq", "tournament_market_detail")
    for kind, body in [
        ("kalshi_snapshot", k),
        ("kalshi_delta", delta),
        ("polymarket_book", json.dumps(p)),
        ("susq_rest", s),
    ]:
        journal.append(kind, body, event().at, event().market, 1)
    records = journal.records()
    assert len(records) == 4
    assert all(row["received_at"] == event().at.isoformat() for row in records)
    assert KalshiOrderBook.from_snapshot(str(records[0]["body"])).apply_delta(
        str(records[1]["body"])
    ) == KalshiOrderBook.from_snapshot(k).apply_delta(delta)
    assert parse_book(
        str(records[2]["body"]), expected_token_id=Identifier(p["asset_id"])
    ) == parse_book(json.dumps(p), expected_token_id=Identifier(p["asset_id"]))
    assert parse_tournament_market_detail(
        str(records[3]["body"])
    ) == parse_tournament_market_detail(s)
    assert SourceJournal(journal.path).verify() == journal.verify()
    assert journal.path.stat().st_mode & 0o777 == 0o600


def test_authentication_account_and_unknown_nested_fields_never_persist(
    repo_root: Path, tmp_path: Path
) -> None:
    journal = SourceJournal(tmp_path / "source.sqlite3")
    for kind, raw in [
        ("phx_reply", '{"token":"private-fixture"}'),
        ("susq_account", fixture(repo_root, "susq", "account")),
        ("kalshi_snapshot", '{"headers":{"Authorization":"private-fixture"}}'),
    ]:
        with pytest.raises((JournalError, ValueError)):
            journal.append(kind, raw, event().at, event().market, 1)
    raw = json.loads(fixture(repo_root, "susq", "tournament_market_detail"))
    raw["exchanges"][0]["bids"][0]["privateKey"] = "private-fixture"
    with pytest.raises(JournalError):
        journal.append("susq_rest", json.dumps(raw), event().at, event().market, 1)
    assert journal.verify() == (0, "0" * 64)
    assert b"private-fixture" not in journal.path.read_bytes()


def test_concurrent_writers_are_atomic_and_tampering_fails_closed(
    repo_root: Path, tmp_path: Path
) -> None:
    journal = SourceJournal(tmp_path / "source.sqlite3")
    raw = fixture(repo_root, "kalshi", "orderbook_snapshot")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda _: journal.append("kalshi_snapshot", raw, event().at, event().market, 1),
                range(12),
            )
        )
    assert journal.verify()[0] == 12
    with closing(sqlite3.connect(journal.path)) as db:
        db.execute("UPDATE source SET payload=? WHERE revision=2", (b"{}",))
        db.commit()
    with pytest.raises(JournalError, match="chain_invalid"):
        journal.verify()


def test_source_limits_and_failed_transaction_preserve_committed_prefix(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = SourceJournal(tmp_path / "source.sqlite3")
    raw = fixture(repo_root, "kalshi", "orderbook_snapshot")
    journal.append("kalshi_snapshot", raw, event().at, event().market, 1)
    before = journal.verify()
    monkeypatch.setattr("susqali.storage.source.LIMIT", 8192)
    with pytest.raises(JournalError, match="size_limit"):
        journal.append("kalshi_snapshot", raw, event().at, event().market, 1)
    monkeypatch.setattr("susqali.storage.source.LIMIT", 50_000_000)
    assert journal.verify() == before
    link = tmp_path / "link.sqlite3"
    link.symlink_to(journal.path)
    with pytest.raises(JournalError, match="path_invalid"):
        SourceJournal(link)


def test_driver_records_book_payloads_and_same_receipt_clock_only(
    repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric import ed25519

    from susqali.adapters.kalshi.auth import KalshiCredentials
    from susqali.adapters.kalshi.stream import run_kalshi_stream
    from susqali.operations.secrets import ApiCredential
    from tests.integration.test_websocket_streams import (
        FakeConnector,
        FakeSocket,
        VirtualClock,
        kalshi_messages,
    )

    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )
    journal = SourceJournal(tmp_path / "source.sqlite3")

    def record(kind: str, raw: str | bytes, at: object, connection: int) -> None:
        assert at == event().at
        journal.append(kind, raw, event().at, event().market, connection)

    result = asyncio.run(
        run_kalshi_stream(
            KalshiCredentials(
                ApiCredential("private-fixture"), ed25519.Ed25519PrivateKey.generate()
            ),
            ticker="FED-23DEC-T3.00",
            market=event().market,
            duration_seconds=2,
            connector=FakeConnector([FakeSocket(kalshi_messages(repo_root), timer)]),
            clock=lambda: event().at,
            sleeper=timer.sleep,
            on_source=record,
        )
    )
    assert journal.verify()[0] == 2
    assert all(q.received_timestamp == event().at for q in result.quotes)
    assert "private-fixture" not in str(journal.records())


def test_source_storage_failure_escapes_driver_instead_of_reconnecting(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric import ed25519

    from susqali.adapters.kalshi.auth import KalshiCredentials
    from susqali.adapters.kalshi.stream import run_kalshi_stream
    from susqali.operations.secrets import ApiCredential
    from tests.integration.test_websocket_streams import (
        FakeConnector,
        FakeSocket,
        VirtualClock,
        kalshi_messages,
    )

    timer = VirtualClock()
    monkeypatch.setattr(
        "susqali.adapters.kalshi.stream.time", SimpleNamespace(monotonic=timer.monotonic)
    )

    def failed(*args: object) -> None:
        raise JournalError("source_write_failed")

    with pytest.raises(JournalError, match="source_write_failed"):
        asyncio.run(
            run_kalshi_stream(
                KalshiCredentials(ApiCredential("fixture"), ed25519.Ed25519PrivateKey.generate()),
                ticker="FED-23DEC-T3.00",
                market=event().market,
                duration_seconds=2,
                connector=FakeConnector([FakeSocket(kalshi_messages(repo_root), timer)]),
                clock=lambda: event().at,
                sleeper=timer.sleep,
                on_source=failed,
            )
        )


def test_source_archive_restore_and_manifest_conflicts(repo_root: Path, tmp_path: Path) -> None:
    import hashlib
    import zipfile

    from susqali.storage.archive import archive_journal, restore_archive
    from susqali.storage.live import JournalSink, LiveJournal

    canonical = LiveJournal(tmp_path / "canonical.sqlite3")
    quote = event().quote
    assert quote is not None
    JournalSink(canonical, "fixture").quote(quote, "snapshot")
    wire = SourceJournal(tmp_path / "source.sqlite3")
    wire.append(
        "susq_rest",
        fixture(repo_root, "susq", "tournament_market_detail"),
        event().at,
        event().market,
        1,
    )
    bundle = tmp_path / "capture.zip"
    archive_journal(canonical.path, bundle, source_evidence=wire.path)
    restored = tmp_path / "restored"
    assert restore_archive(bundle, restored) == canonical.verify()
    assert SourceJournal(restored / "source.sqlite3").records() == wire.records()
    backup = tmp_path / "source-backup.sqlite3"
    assert wire.backup(backup) == hashlib.sha256(backup.read_bytes()).hexdigest()
    with pytest.raises(JournalError, match="destination_exists"):
        wire.backup(backup)
    with zipfile.ZipFile(bundle) as archive:
        payloads = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(payloads["manifest.json"])
    manifest["source_chain_sha256"] = "0" * 64
    payloads["manifest.json"] = json.dumps(manifest).encode()
    conflict = tmp_path / "conflict.zip"
    with zipfile.ZipFile(conflict, "w") as archive:
        for name, payload in payloads.items():
            archive.writestr(name, payload)
    with pytest.raises(JournalError, match="restore_failed"):
        restore_archive(conflict, tmp_path / "conflict-restored")


def test_batch_redaction_preserves_adapter_state_and_gap_semantics(repo_root: Path) -> None:
    from susqali.adapters.streaming import message_object
    from tests.unit.test_susq_stream import TID, batch, state

    raw = batch()
    raw["delivery"].update(
        correlationId="private-correlation",
        model="market_book",
        sourceSequenceFrom=11,
        sourceSequenceThrough=11,
    )
    raw["trades"] = [
        {
            "marketId": 318,
            "tournamentId": TID,
            "sequence": 12,
            "makerUserId": "private-fixture",
            "takerOrderId": "private-order",
        }
    ]
    envelope = {
        "event": "broadcast",
        "topic": "realtime:tournament:public:market:318",
        "payload": {"event": "market_batch", "payload": raw},
    }
    cleaned = sanitized_body("susq_batch", exact_json(envelope))
    assert "private-fixture" not in cleaned and "private-order" not in cleaned
    assert "private-correlation" not in cleaned and "correlationId" not in cleaned
    payload = message_object(cleaned)["payload"]
    assert isinstance(payload, dict)
    restored = payload["payload"]
    assert isinstance(restored, dict)
    assert state(repo_root).accept_batch(restored) == state(repo_root).accept_batch(raw)
    assert sanitized_body("susq_batch", cleaned) == cleaned
    raw["delivery"]["previousRevision"] = 6
    raw["delivery"]["revision"] = 7
    payload = message_object(sanitized_body("susq_batch", exact_json(envelope)))["payload"]
    assert isinstance(payload, dict)
    restored = payload["payload"]
    assert isinstance(restored, dict)
    assert state(repo_root).accept_batch(restored).resync_required


def test_source_cli_reports_digests_without_bodies(
    repo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from susqali.app.cli import main

    journal = SourceJournal(tmp_path / "source.sqlite3")
    journal.append(
        "susq_rest",
        fixture(repo_root, "susq", "tournament_market_detail"),
        event().at,
        event().market,
        1,
    )
    assert main(["verify-source", str(journal.path)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["source_records"] == 1
    assert "body" not in output and "Synthetic test market" not in str(output)
    missing = tmp_path / "missing.sqlite3"
    assert main(["verify-source", str(missing)]) == 2
    assert not missing.exists()


def test_scoped_competition_sources_cover_markets_without_canonical_keys(
    tmp_path: Path, repo_root: Path
) -> None:
    journal = SourceJournal(tmp_path / "source.sqlite3")
    body = json.loads(fixture(repo_root, "susq", "tournament_market_detail"))
    body["id"] = "318"
    raw = json.dumps(body)
    identifier = str(json.loads(raw)["id"])
    journal.append_scoped("susq_rest", raw, event().at, identifier, 1)
    journal.append_scoped(
        "susq_control",
        json.dumps(
            {
                "event": "broadcast",
                "payload": {"event": "book_dirty", "payload": {"privateUser": "do-not-store"}},
            }
        ),
        event().at,
        identifier,
        1,
    )
    rows = journal.records()
    assert all(row["schema_version"] == 2 and row["venue_market_id"] == identifier for row in rows)
    assert all("market_key" not in row for row in rows)
    assert "do-not-store" not in str(rows)
    destination = tmp_path / "backup.sqlite3"
    journal.backup(destination)
    assert SourceJournal(destination).records() == rows
    with pytest.raises(JournalError, match="scope_invalid"):
        journal.append_scoped("susq_rest", raw, event().at, "999", 1)


@pytest.mark.parametrize(
    "kind,identifier,connection",
    [
        ("polymarket_rest", "318", 1),
        ("susq_batch", "wrong", 1),
        ("susq_batch", "318", True),
        ("susq_batch", "318", 0),
    ],
)
def test_scoped_source_rejects_invalid_scope_without_recording(
    tmp_path: Path, kind: str, identifier: str, connection: int
) -> None:
    journal = SourceJournal(tmp_path / "source.sqlite3")
    with pytest.raises(JournalError):
        journal.append_scoped(kind, "{}", event().at, identifier, connection)
    assert journal.verify()[0] == 0
