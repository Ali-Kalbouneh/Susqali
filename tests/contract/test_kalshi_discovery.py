import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from susqali.adapters.kalshi import discovery
from susqali.adapters.kalshi.discovery import KalshiDiscoveryError, parse_discovery_page

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/kalshi/events_nested.json"


def test_nested_discovery_page_preserves_ids_rules_and_cursor() -> None:
    page = parse_discovery_page(FIXTURE.read_bytes())
    assert page.cursor == ""
    assert len(page.events) == 1
    event = page.events[0]
    assert event.ticker.value == "DEMO-EVENT"
    assert event.title == "Demo event"
    assert len(event.markets) == 1
    market = event.markets[0]
    assert market.ticker.value == "DEMO-EVENT-YES"
    assert market.event_ticker == event.ticker
    assert market.status == "open"
    assert market.rules_primary == "Demo primary settlement rule."
    assert market.updated_time == datetime(2026, 9, 29, 16, tzinfo=UTC)


def test_documented_unconsumed_fields_do_not_change_parsed_identity() -> None:
    raw = json.loads(FIXTURE.read_text())
    raw["events"][0]["unconsumed_documented_field"] = {"new": "value"}
    raw["events"][0]["markets"][0]["yes_bid_dollars"] = "0.56"
    page = parse_discovery_page(json.dumps(raw))
    assert page.events[0].markets[0].ticker.value == "DEMO-EVENT-YES"


def test_empty_secondary_descriptive_fields_are_preserved() -> None:
    raw = json.loads(FIXTURE.read_text())
    market = raw["events"][0]["markets"][0]
    market.update(subtitle="", yes_sub_title="", no_sub_title="", rules_secondary="")
    parsed = parse_discovery_page(json.dumps(raw)).events[0].markets[0]
    assert (parsed.subtitle, parsed.yes_subtitle, parsed.no_subtitle) == ("", "", "")
    assert parsed.rules_secondary == ""


def test_documented_optional_subtitle_does_not_block_required_identity() -> None:
    raw = json.loads(FIXTURE.read_text())
    market = raw["events"][0]["markets"][0]
    del market["subtitle"]
    parsed = parse_discovery_page(json.dumps(raw)).events[0].markets[0]
    assert parsed.subtitle == ""
    assert parsed.title == market["title"]
    assert parsed.rules_primary == market["rules_primary"]
    assert parsed.updated_time == datetime(2026, 9, 29, 16, tzinfo=UTC)
    del market["title"]
    with pytest.raises(KalshiDiscoveryError, match="required metadata"):
        parse_discovery_page(json.dumps(raw))


@pytest.mark.parametrize(
    "raw",
    [
        b'{"events":[],"events":[],"cursor":""}',
        b'{"events":{},"cursor":""}',
        b'{"events":[],"cursor":false}',
        b'{"events":[{"event_ticker":"DEMO","category":"x","markets":[]}],"cursor":""}',
    ],
)
def test_invalid_discovery_envelopes_fail_closed(raw: bytes) -> None:
    with pytest.raises(KalshiDiscoveryError):
        parse_discovery_page(raw)


def test_market_event_relationship_must_match() -> None:
    raw = json.loads(FIXTURE.read_text())
    raw["events"][0]["markets"][0]["event_ticker"] = "DIFFERENT-EVENT"
    with pytest.raises(KalshiDiscoveryError, match="different event"):
        parse_discovery_page(json.dumps(raw))


def test_duplicate_markets_are_rejected() -> None:
    raw = json.loads(FIXTURE.read_text())
    raw["events"][0]["markets"].append(raw["events"][0]["markets"][0])
    with pytest.raises(KalshiDiscoveryError, match="Duplicate market"):
        parse_discovery_page(json.dumps(raw))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_ticker", "bad ticker"),
        ("title", ""),
        ("category", 4),
        ("markets", {}),
    ],
)
def test_event_fields_are_validated(field: str, value: object) -> None:
    raw = json.loads(FIXTURE.read_text())
    raw["events"][0][field] = value
    with pytest.raises(KalshiDiscoveryError):
        parse_discovery_page(json.dumps(raw))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ticker", "bad ticker"),
        ("subtitle", None),
        ("subtitle", 1),
        ("title", ""),
        ("status", 3),
        ("updated_time", "2026-09-29 16:00:00"),
        ("updated_time", "not-a-time"),
    ],
)
def test_market_fields_are_validated(field: str, value: object) -> None:
    raw = json.loads(FIXTURE.read_text())
    raw["events"][0]["markets"][0][field] = value
    with pytest.raises(KalshiDiscoveryError):
        parse_discovery_page(json.dumps(raw))


def test_page_json_size_and_duplicate_event_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discovery, "MAX_RESPONSE_BYTES", 10)
    with pytest.raises(KalshiDiscoveryError, match="size limit"):
        parse_discovery_page(b" " * 11)
    monkeypatch.setattr(discovery, "MAX_RESPONSE_BYTES", 5_000_000)
    raw = json.loads(FIXTURE.read_text())
    raw["events"].append(raw["events"][0])
    with pytest.raises(KalshiDiscoveryError, match="Duplicate event"):
        parse_discovery_page(json.dumps(raw))
