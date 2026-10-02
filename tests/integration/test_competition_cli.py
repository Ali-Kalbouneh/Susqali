import json
from decimal import Decimal
from typing import Any

import pytest

from susqali.adapters.susq.prices import DiscoveryPrice
from susqali.app.cli import main
from susqali.operations.secrets import ApiCredential


@pytest.mark.parametrize(
    "catalog_matches,initialized,expected",
    [
        (True, True, 0),
        (True, False, 2),
        (False, True, 2),
    ],
)
def test_incomplete_stream_or_changed_catalog_cannot_report_success(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    catalog_matches: bool,
    initialized: bool,
    expected: int,
) -> None:
    monkeypatch.setattr(
        "susqali.app.cli.load_aws_api_credential", lambda **kw: ApiCredential("synthetic")
    )
    monkeypatch.setattr("susqali.app.cli.read_tournament_catalog", lambda *a: object())
    monkeypatch.setattr("susqali.app.cli.load_competition_markets", lambda: ())
    monkeypatch.setattr(
        "susqali.app.cli.competition_coverage",
        lambda *a: {
            "event": "competition_catalog_checked",
            "catalog_matches_registry": catalog_matches,
            "order_submission_available": False,
        },
    )
    monkeypatch.setattr("susqali.app.cli.tournament_identity", lambda *a: "synthetic-tournament")

    async def stream(*args: Any, **kwargs: Any) -> dict[str, object]:
        return {"initialization_complete": initialized, "order_submission_available": False}

    monkeypatch.setattr("susqali.app.cli.run_competition_stream", stream)
    assert main(["probe-competition", "--instance-role", "--stream"]) == expected
    report = json.loads(capsys.readouterr().out)
    assert not report["order_submission_available"]
    assert report["stream"]["initialization_complete"] is initialized


def test_installed_policy_diagnostic_displays_only_public_caps(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["check-canary-policy"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["canary_policy"]["maximum_order_notional"] == "100"
    assert not report["canary_policy"]["order_submission_available"]


def test_bulk_price_diagnostic_has_no_execution_or_freshness_authority(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "susqali.app.cli.load_aws_api_credential", lambda **kw: ApiCredential("synthetic")
    )
    monkeypatch.setattr("susqali.app.cli.read_tournament_catalog", lambda *a: object())
    monkeypatch.setattr("susqali.app.cli.load_competition_markets", lambda: ())
    monkeypatch.setattr(
        "susqali.app.cli.competition_coverage",
        lambda *a: {"catalog_matches_registry": True, "order_submission_available": False},
    )
    monkeypatch.setattr("susqali.app.cli.tournament_identity", lambda *a: "synthetic-tournament")
    monkeypatch.setattr(
        "susqali.app.cli.read_competition_prices",
        lambda *a: (DiscoveryPrice("36", "318", "YES", None, Decimal(0), Decimal(1), Decimal(1)),),
    )
    assert main(["probe-competition", "--instance-role", "--prices"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["discovery_prices"] == {
        "exchanges": 1,
        "batches": 1,
        "two_sided": 1,
        "execution_depth_verified": False,
        "source_freshness_verified": False,
    }
    assert not report["order_submission_available"]
