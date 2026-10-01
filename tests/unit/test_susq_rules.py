import json
from typing import Any

import pytest

from susqali.adapters.public_http import PublicEndpoint, PublicReadError, public_url
from susqali.adapters.susq.rules import parse_election_terms
from susqali.operations.capture_markets import load_capture_markets

TITLE = "Will the Democratic Party win the AL-02 House race?"
TOURNAMENT = "00000000-0000-4000-8000-000000000001"


def candidate() -> dict[str, Any]:
    return {
        "id": 318,
        "title": TITLE,
        "profileId": "private-profile-sentinel",
        "tournaments": [{"id": TOURNAMENT, "slug": "midterm-elections"}],
        "rootNode": {
            "nodeType": "contract",
            "marketId": 318,
            "title": TITLE,
            "contractType": "Election Outcome",
            "settlementOptions": ["YES"],
            "settledWith": None,
            "settlementDate": "2026-11-04T17:00:00.000Z",
            "contractDetails": {
                "raceId": "64242",
                "stageId": "99551",
                "usState": "AL",
                "raceName": "U.S. House Alabama District 2",
                "raceStage": "General",
                "winnerName": "Democratic Party",
                "officeLevel": "Federal",
                "contractType": "Election Outcome",
                "electionDate": "2026-11-03",
                "resolutionType": "Party Winner",
            },
        },
    }


def page(value: object) -> bytes:
    body = "0:" + json.dumps(value) + "\n"
    return ("<script>self.__next_f.push(" + json.dumps([1, body]) + ")</script>").encode()


def parse(raw: bytes) -> str:
    item = load_capture_markets(("318",))[0]
    return parse_election_terms(
        raw, market_id="318", title=TITLE, tournament_id=TOURNAMENT, market=item.market
    ).material_json


def test_public_hydration_terms_minimize_data_and_preserve_material_mutations() -> None:
    raw = candidate()
    material = parse(page({"nested_json": json.dumps(raw)}))
    assert "private-profile-sentinel" not in material
    assert json.loads(material)["contract_details"]["raceId"] == "64242"
    raw["rootNode"]["settlementDate"] = "2026-11-05T17:00:00Z"
    assert parse(page(raw)) != material
    assert public_url(PublicEndpoint.SUSQ_RULE_PAGE, "318") == (
        "https://sig.thesuper.market/markets/318?tournament=midterm-elections"
    )
    for bad in ("../318", "318?token=secret", "https://evil.example", ""):
        with pytest.raises(PublicReadError):
            public_url(PublicEndpoint.SUSQ_RULE_PAGE, bad)


@pytest.mark.parametrize(
    "field,value",
    [
        ("electionDate", "2026-11-04"),
        ("usState", "AK"),
        ("raceName", "U.S. House Alabama District 3"),
        ("winnerName", "Republican Party"),
        ("resolutionType", "Candidate Winner"),
        ("raceStage", "Primary"),
        ("officeLevel", "State"),
        ("contractType", "Custom"),
        ("raceId", "x"),
        ("stageId", "1" * 21),
        ("raceId", 42),
        ("winnerName", ""),
    ],
)
def test_election_identity_mutations_fail_closed(field: str, value: object) -> None:
    raw = candidate()
    raw["rootNode"]["contractDetails"][field] = value
    with pytest.raises(PublicReadError):
        parse(page(raw))


@pytest.mark.parametrize(
    "field,value",
    [
        ("nodeType", "group"),
        ("marketId", 319),
        ("title", "other"),
        ("contractType", "Other"),
        ("settlementOptions", ["YES", "NO"]),
        ("settledWith", "YES"),
        ("contractDetails", {}),
        ("settlementDate", "2026-11-02T12:00:00Z"),
        ("settlementDate", "2026-11-04T12:00:00"),
        ("settlementDate", "invalid"),
    ],
)
def test_contract_shape_mutations_fail_closed(field: str, value: object) -> None:
    raw = candidate()
    raw["rootNode"][field] = value
    with pytest.raises(PublicReadError):
        parse(page(raw))


def test_scope_ambiguity_and_structure_limits() -> None:
    raw = candidate()
    for bad in (
        [],
        [raw, raw],
        {"id": 318},
        {**raw, "title": "other"},
        {**raw, "tournaments": []},
        {**raw, "tournaments": [*raw["tournaments"]] * 2},
    ):
        with pytest.raises(PublicReadError):
            parse(page(bad))
    for bad_page in (
        b"x" * 1_000_001,
        b"\xff",
        b"<script>self.__next_f.push(invalid)",
        page([0] * 20001),
        b'self.__next_f.push([1,"0:{\\"id\\":318,\\"id\\":319}\\n"])',
    ):
        with pytest.raises(PublicReadError):
            parse(bad_page)
    nested: object = raw
    for _ in range(66):
        nested = [nested]
    with pytest.raises(PublicReadError, match="structure_limit"):
        parse(page(nested))
    # The real page has presentation branches deeper than 20 nodes.
    nested = raw
    for _ in range(25):
        nested = [nested]
    assert parse(page(nested)) == parse(page(raw))
