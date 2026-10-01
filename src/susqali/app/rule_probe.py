"""Fresh scoped identity and rule checksums, without semantic equivalence approval."""

import hashlib
import json
from datetime import datetime

from susqali.adapters.kalshi.discovery import _market
from susqali.adapters.polymarket.discovery import parse_market
from susqali.adapters.public_http import PublicEndpoint, PublicReadError, PublicTransport
from susqali.adapters.streaming import message_object
from susqali.adapters.susq.account import parse_cash
from susqali.adapters.susq.http import TournamentEndpoint
from susqali.adapters.susq.readonly import parse_tournament_market_detail
from susqali.adapters.susq.rules import parse_election_terms
from susqali.app.account_probe import AccountReader, _body
from susqali.domain.values import Identifier, utc
from susqali.operations.capture_markets import CaptureMarket


def probe_rules(
    item: CaptureMarket, public: PublicTransport, susq: AccountReader, *, structure: bool = False
) -> dict[str, object]:
    k_raw = _body(public.get(PublicEndpoint.KALSHI_MARKET, item.kalshi_ticker))
    k_root = message_object(k_raw)
    parent = item.kalshi_ticker.rsplit("-", 1)[0]
    k = _market(k_root.get("market"), Identifier(parent))
    if (
        k.ticker.value != item.kalshi_ticker
        or k.title != item.kalshi_title
        or k.market_type != "binary"
        or k.status != "active"
    ):
        raise PublicReadError("kalshi_identity_changed")
    p_raw = _body(public.get(PublicEndpoint.POLYMARKET_MARKET, item.polymarket_id))
    p_root = message_object(p_raw)
    p = parse_market(p_raw)
    description = p_root.get("description")
    if (
        p.market_id.value != item.polymarket_id
        or p.question != item.polymarket_title
        or p_root.get("active") is not True
        or p_root.get("closed") is not False
        or not isinstance(description, str)
        or not 1 <= len(description) <= 100000
    ):
        raise PublicReadError("polymarket_rules_or_identity_unavailable")
    s_raw = _body(
        susq.get(TournamentEndpoint.MARKET_DETAIL, "midterm-elections", item.susq_market_id)
    )
    s = parse_tournament_market_detail(s_raw)
    if (
        s.market_id.value != item.susq_market_id
        or s.title != item.susq_title
        or s.status != "open"
        or s.is_composite
        or s.is_multi_outcome
    ):
        raise PublicReadError("susq_identity_changed")
    kalshi_rules = json.dumps([k.rules_primary, k.rules_secondary], separators=(",", ":")).encode()
    terms: dict[str, object] = {}
    if structure:
        cash = parse_cash(
            _body(susq.get(TournamentEndpoint.INFO, "midterm-elections")), "midterm-elections"
        )
        witness = parse_election_terms(
            _body(public.get(PublicEndpoint.SUSQ_RULE_PAGE, item.susq_market_id)),
            market_id=item.susq_market_id,
            title=item.susq_title,
            tournament_id=cash.tournament_id,
            market=item.market,
        )
        settlement = json.loads(witness.material_json)["settlement_date"]
        changed = (
            item.susq_settlement_date is None
            or settlement
            != utc(
                datetime.fromisoformat(item.susq_settlement_date.replace("Z", "+00:00"))
            ).isoformat()
        )
        terms = {
            "susq_structured_terms_sha256": witness.sha256,
            "susq_structured_election_identity_verified": True,
            "susq_settlement_date": settlement,
            "susq_settlement_date_changed_since_registry": changed,
            "full_resolution_source_clause_available": False,
        }
    return {
        "market_key": item.market.stable_key(),
        "identity_checks_passed": True,
        "kalshi_rules_sha256": hashlib.sha256(kalshi_rules).hexdigest(),
        "polymarket_rules_sha256": hashlib.sha256(description.encode()).hexdigest(),
        "susq_metadata_sha256": hashlib.sha256(s_raw).hexdigest(),
        "registry_sha256": item.registry_sha256,
        **terms,
        "mapping_approved": False,
        "reason": "susq_scoped_rule_text_and_semantic_equivalence_unverified",
    }
