import hashlib
import json
import zipfile
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from susqali.app.capture_rotation import CaptureRotation
from susqali.app.captured_shadow import replay_captured
from susqali.operations.config import ConfigurationError
from susqali.operations.research_config import load_research_config, research_config_from_snapshot
from susqali.storage.archive import archive_journal, restore_archive
from susqali.storage.capture_context import capture_context, decode_context
from susqali.storage.live import JournalError, LiveJournal
from tests.integration.test_live_journal import event


def recorded(tmp_path: Path, repo_root: Path) -> tuple[dict[str, object], Path]:
    config = load_research_config(repo_root / "config/research.toml")
    rotation = CaptureRotation(tmp_path, config)
    quote = event().quote
    assert quote is not None
    rotation.quote(quote, "snapshot", quote.market)
    rotation.source(
        "kalshi_snapshot",
        (repo_root / "tests/fixtures/kalshi/orderbook_snapshot.json").read_bytes(),
        quote.received_timestamp,
        1,
        quote.market,
    )
    old = rotation.rotate(event().at + timedelta(seconds=60))
    rotation.finish(old, event().at + timedelta(seconds=60))
    summary = rotation.finish(rotation.current, event().at + timedelta(seconds=61))
    return summary, tmp_path / f"backup-{summary['segment']}.sqlite3"


def test_archive_restores_original_policy_and_segment_link_after_policy_changes(
    tmp_path: Path, repo_root: Path
) -> None:
    summary, source = recorded(tmp_path, repo_root)
    policy = research_config_from_snapshot(summary["research_policy"])
    context = capture_context({**summary, "unrelated_diagnostic": "private-sentinel"})
    assert b"private-sentinel" not in context
    archive = tmp_path / "bundle.zip"
    archive_journal(
        source,
        archive,
        source_evidence=tmp_path / f"source-{summary['segment']}.sqlite3",
        context=context,
    )
    destination = tmp_path / "restored"
    restore_archive(archive, destination)
    saved = decode_context((destination / "context.json").read_bytes())
    assert saved["previous_segment"] == summary["previous_segment"]
    assert saved["research_config_hash"] == policy.config_hash
    events = LiveJournal(destination / "journal.sqlite3").events()
    assert (
        replay_captured(events, research_config_from_snapshot(saved["research_policy"])).digest()
        == summary["blocked_shadow_sha256"]
    )
    changed = replace(
        policy,
        valuation=replace(
            policy.valuation,
            reference=replace(policy.valuation.reference, sigma_epsilon=Decimal("0.002")),
        ),
    )
    assert replay_captured(events, changed).digest() != summary["blocked_shadow_sha256"]
    assert (destination / "context.json").stat().st_mode & 0o777 == 0o600
    with zipfile.ZipFile(archive) as z:
        assert json.loads(z.read("manifest.json"))["schema_version"] == 3


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("segment", "bad"),
        ("previous_segment", "bad"),
        ("hypothetical_account", False),
        ("research_config_hash", "0" * 64),
        ("blocked_shadow_sha256", "bad"),
        ("replay_configuration_sha256", 123),
    ],
)
def test_context_invalid_identity_authority_and_hash_fail_closed(
    tmp_path: Path, repo_root: Path, field: str, value: object
) -> None:
    summary, _ = recorded(tmp_path, repo_root)
    original = json.loads(capture_context(summary))
    original[field] = value
    with pytest.raises(JournalError):
        decode_context(json.dumps(original).encode())
    for bad in (b"x" * 65537, b"\xff", b'{"segment":1,"segment":2}', b"[]"):
        with pytest.raises(JournalError):
            decode_context(bad)
    original = json.loads(capture_context(summary))
    original["previous_segment"] = original["segment"]
    with pytest.raises(JournalError):
        decode_context(json.dumps(original).encode())
    with pytest.raises(JournalError):
        capture_context({})


def test_manifest_rehash_does_not_hide_wrong_replay_or_unknown_context_fields(
    tmp_path: Path, repo_root: Path
) -> None:
    summary, source = recorded(tmp_path, repo_root)
    archive = tmp_path / "original.zip"
    archive_journal(source, archive, context=capture_context(summary))
    with zipfile.ZipFile(archive) as z:
        original = {name: z.read(name) for name in z.namelist()}
    for i, mutation in enumerate(("digest", "extra")):
        payloads = dict(original)
        context = json.loads(payloads["context.json"])
        if mutation == "digest":
            context["blocked_shadow_sha256"] = "0" * 64
        else:
            context["private_data"] = "private-sentinel"
        payloads["context.json"] = json.dumps(context).encode()
        manifest = json.loads(payloads["manifest.json"])
        manifest["sha256"]["context.json"] = hashlib.sha256(payloads["context.json"]).hexdigest()
        payloads["manifest.json"] = json.dumps(manifest).encode()
        corrupt = tmp_path / f"corrupt-{i}.zip"
        with zipfile.ZipFile(corrupt, "w") as z:
            for name, payload in payloads.items():
                z.writestr(name, payload)
        with pytest.raises(JournalError):
            restore_archive(corrupt, tmp_path / f"bad-restore-{i}")
    wrong = {**summary, "blocked_shadow_sha256": "0" * 64}
    with pytest.raises(JournalError):
        archive_journal(source, tmp_path / "rejected.zip", context=capture_context(wrong))
    assert not (tmp_path / "rejected.zip").exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "schema",
        "authority",
        "orders",
        "promotion",
        "estimator",
        "cost_source",
        "valuation_authority",
        "valuation_orders",
        "reliability",
        "reliability_shape",
        "cost",
        "horizons",
        "delay",
        "age",
        "queue",
        "extra",
    ],
)
def test_research_snapshot_cannot_smuggle_authority_or_inexact_fields(
    repo_root: Path, mutation: str
) -> None:
    snapshot: dict[str, Any] = load_research_config(
        repo_root / "config/research.toml"
    ).public_summary()
    if mutation == "schema":
        snapshot["schema_version"] = True
    elif mutation == "authority":
        snapshot["authority"] = "live"
    elif mutation == "orders":
        snapshot["order_submission_available"] = True
    elif mutation == "promotion":
        snapshot["promotion_available"] = True
    elif mutation == "estimator":
        snapshot["valuation"]["estimator"] = "calibrated"
    elif mutation == "cost_source":
        snapshot["valuation"]["cost_source"] = "venue"
    elif mutation == "valuation_authority":
        snapshot["valuation"]["authority"] = "live"
    elif mutation == "valuation_orders":
        snapshot["valuation"]["order_submission_available"] = True
    elif mutation == "reliability":
        snapshot["valuation"]["reference"]["venue_reliability"][0][0] = "susq"
    elif mutation == "reliability_shape":
        snapshot["valuation"]["reference"]["venue_reliability"] = [[]]
    elif mutation == "cost":
        snapshot["valuation"]["edge"]["per_contract_cost"] = "0.01"
    elif mutation == "horizons":
        snapshot["measurement"]["horizons_ms"] = [True]
    elif mutation == "delay":
        snapshot["measurement"]["maximum_delay_ms"] = True
    elif mutation == "age":
        snapshot["measurement"]["maximum_age_ms"] = "1"
    elif mutation == "queue":
        snapshot["queue_model"] = 1
    elif mutation == "extra":
        snapshot["api_key"] = "private-sentinel"
    with pytest.raises(ConfigurationError) as error:
        research_config_from_snapshot(snapshot)
    assert "private-sentinel" not in str(error.value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("code_revision", "wrong"),
        ("code_revision", None),
        ("registry_sha256", "wrong"),
        ("tournament_id", "wrong"),
        ("reference_market_ids", ["318", "318"]),
        ("reference_market_ids", ["private-key"]),
        ("reference_market_ids", "318"),
        ("reference_market_ids", [True]),
        ("reference_market_ids", []),
    ],
)
def test_versioned_provenance_rejects_invalid_or_private_identifiers(
    tmp_path: Path, repo_root: Path, field: str, value: object
) -> None:
    summary, _ = recorded(tmp_path, repo_root)
    summary.update(
        code_revision="a" * 40,
        registry_sha256="b" * 64,
        tournament_id="00000000-0000-0000-0000-000000000001",
        reference_market_ids=["318"],
    )
    payload = json.loads(capture_context(summary))
    assert payload["schema_version"] == 2
    payload[field] = value
    with pytest.raises(JournalError):
        decode_context(json.dumps(payload).encode())
