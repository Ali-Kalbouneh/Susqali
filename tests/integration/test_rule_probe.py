import json
from pathlib import Path
from typing import Any

import pytest

from susqali.adapters.public_http import (
    PublicEndpoint,
    PublicHttpTransport,
    PublicReadError,
    PublicResponse,
    public_url,
)
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.app.cli import main
from susqali.app.rule_probe import probe_rules
from susqali.operations.capture_markets import load_capture_markets
from susqali.operations.secrets import ApiCredential


class Public:
    def __init__(self, *, fault: str = "") -> None:
        self.fault = fault

    def get(self, endpoint: PublicEndpoint, identifier: str) -> PublicResponse:
        item = load_capture_markets(("318",))[0]
        if endpoint is PublicEndpoint.KALSHI_MARKET:
            raw: dict[str, Any] = dict(
                ticker=item.kalshi_ticker,
                event_ticker="KXHOUSERACE-AL02-26",
                title=item.kalshi_title,
                market_type="binary",
                subtitle="",
                yes_sub_title="",
                no_sub_title="",
                status="active",
                rules_primary="Synthetic rule",
                rules_secondary="",
                updated_time="2026-10-01T12:00:00Z",
            )
            if self.fault == "kalshi":
                raw["title"] = "different"
            return PublicResponse(200, json.dumps({"market": raw}).encode())
        raw = json.loads(Path("tests/fixtures/polymarket/market_detail.json").read_bytes())
        raw.update(
            id=item.polymarket_id,
            question=item.polymarket_title,
            description="Synthetic rules",
            active=True,
            closed=False,
        )
        if self.fault == "polymarket":
            raw["description"] = None
        return PublicResponse(200, json.dumps(raw).encode())


class Susq:
    def __init__(self, *, fault: bool = False) -> None:
        self.fault = fault

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        assert (
            endpoint is TournamentEndpoint.MARKET_DETAIL
            and slug == "midterm-elections"
            and market_id == "318"
        )
        raw = json.loads(Path("tests/fixtures/susq/tournament_market_detail.json").read_bytes())
        raw.update(id="318", title=load_capture_markets(("318",))[0].susq_title)
        if self.fault:
            raw["status"] = "closed"
        return PublicResponse(200, json.dumps(raw).encode())


def test_fresh_rule_hashes_never_confer_approval(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    item = load_capture_markets(("318",))[0]
    result = probe_rules(item, Public(), Susq())
    assert result["identity_checks_passed"] and result["mapping_approved"] is False
    assert len(str(result["kalshi_rules_sha256"])) == 64
    monkeypatch.setattr(
        "susqali.app.cli.load_aws_api_credential", lambda **_: ApiCredential("test")
    )
    monkeypatch.setattr("susqali.app.cli.TournamentReadTransport", lambda _: Susq())
    monkeypatch.setattr("susqali.app.cli.PublicHttpTransport", lambda **_: Public())
    assert main(["probe-rules"]) == 0
    assert json.loads(capsys.readouterr().out)["mapping_approved"] is False


@pytest.mark.parametrize("fault", ["kalshi", "polymarket", "susq"])
def test_rule_metadata_identity_or_missing_rules_fails_closed(fault: str) -> None:
    with pytest.raises(PublicReadError):
        probe_rules(
            load_capture_markets(("318",))[0], Public(fault=fault), Susq(fault=fault == "susq")
        )


def test_compatibility_host_is_explicit_fixed_and_public_only() -> None:
    assert public_url(
        PublicEndpoint.KALSHI_MARKET, "KX-26-D", kalshi_compatibility=True
    ).startswith("https://api.elections.kalshi.com/")
    urls: list[str] = []

    def fetch(url: str, *_: object) -> PublicResponse:
        urls.append(url)
        return PublicResponse(200, b"{}")

    PublicHttpTransport(kalshi_compatibility=True, fetch=fetch).get(
        PublicEndpoint.KALSHI_MARKET, "KX"
    )
    assert urls[0].startswith("https://api.elections.kalshi.com/")
    with pytest.raises(PublicReadError):
        PublicHttpTransport(kalshi_compatibility="bad")  # type: ignore[arg-type]
    with pytest.raises(PublicReadError):
        public_url(PublicEndpoint.KALSHI_MARKET, "KX", kalshi_compatibility="bad")  # type: ignore[arg-type]


def test_structured_rules_detect_registry_timestamp_mutation_and_stay_blocked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.contract.test_susq_account import cash
    from tests.unit.test_susq_rules import candidate, page

    class StructuredPublic(Public):
        def get(self, endpoint: PublicEndpoint, identifier: str) -> PublicResponse:
            if endpoint is PublicEndpoint.SUSQ_RULE_PAGE:
                value = candidate()
                value["tournaments"][0]["id"] = cash()["id"]
                return PublicResponse(200, page(value))
            return super().get(endpoint, identifier)

    class ScopedSusq(Susq):
        def get(
            self,
            endpoint: TournamentEndpoint,
            slug: str,
            market_id: str | None = None,
            *,
            tournament_id: str | None = None,
            cursor: str | None = None,
        ) -> PublicResponse:
            if endpoint is TournamentEndpoint.INFO:
                return PublicResponse(200, json.dumps(cash()).encode())
            return super().get(
                endpoint, slug, market_id, tournament_id=tournament_id, cursor=cursor
            )

    result = probe_rules(
        load_capture_markets(("318",))[0], StructuredPublic(), ScopedSusq(), structure=True
    )
    assert result["susq_structured_election_identity_verified"] is True
    assert result["susq_settlement_date_changed_since_registry"] is True
    assert result["mapping_approved"] is False
    monkeypatch.setattr(
        "susqali.app.cli.load_aws_api_credential", lambda **kwargs: ApiCredential("test")
    )
    monkeypatch.setattr("susqali.app.cli.TournamentReadTransport", lambda _: ScopedSusq())
    monkeypatch.setattr("susqali.app.cli.PublicHttpTransport", lambda **_: StructuredPublic())
    assert main(["probe-rules", "--structure", "--instance-role"]) == 0
    assert json.loads(capsys.readouterr().out)["mapping_approved"] is False
