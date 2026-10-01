"""Public reference contract diagnostics; never assert mapping or shadow readiness."""

from hashlib import sha256

from susqali.adapters.polymarket.book import PolymarketBookError, parse_book
from susqali.adapters.polymarket.discovery import PolymarketDiscoveryError, parse_market
from susqali.adapters.public_http import (
    PublicEndpoint,
    PublicReadError,
    PublicTransport,
    public_url,
)


def probe_public_references(
    transport: PublicTransport, *, polymarket_market_id: str, kalshi_ticker: str
) -> dict[str, object]:
    """Read only explicit venue identifiers; do not compare or enable their mapping."""
    public_url(PublicEndpoint.POLYMARKET_MARKET, polymarket_market_id)
    public_url(PublicEndpoint.KALSHI_MARKET, kalshi_ticker)
    observations: list[dict[str, object]] = []
    market = None
    for endpoint, identifier in (
        (PublicEndpoint.POLYMARKET_MARKET, polymarket_market_id),
        (PublicEndpoint.KALSHI_MARKET, kalshi_ticker),
    ):
        item: dict[str, object] = {"endpoint": endpoint.value}
        try:
            response = transport.get(endpoint, identifier)
            item["http_status"] = response.status
            if response.status != 200:
                item["health"] = "down"
            elif endpoint is PublicEndpoint.POLYMARKET_MARKET:
                market = parse_market(response.body)
                if market.market_id.value != identifier:
                    raise PolymarketDiscoveryError("Market identity mismatch")
                item.update(health="parsed", response_sha256=sha256(response.body).hexdigest())
            else:
                # Raw success does not prove the metadata contract or rules.
                item.update(health="unvalidated", response_sha256=sha256(response.body).hexdigest())
        except (PublicReadError, PolymarketDiscoveryError):
            market = None if endpoint is PublicEndpoint.POLYMARKET_MARKET else market
            item["health"] = "unusable"
        observations.append(item)
    if market is not None:
        item = {"endpoint": PublicEndpoint.POLYMARKET_BOOK.value}
        try:
            response = transport.get(PublicEndpoint.POLYMARKET_BOOK, market.yes_token_id.value)
            item["http_status"] = response.status
            if response.status == 200:
                book = parse_book(response.body, expected_token_id=market.yes_token_id)
                if book.market_id != market.condition_id:
                    raise PolymarketBookError("Condition identity mismatch")
                item.update(
                    health="parsed",
                    response_sha256=sha256(response.body).hexdigest(),
                    source_timestamp=book.timestamp.isoformat(),
                    bid=str(book.best_bid.price) if book.best_bid else None,
                    ask=str(book.best_ask.price) if book.best_ask else None,
                )
            else:
                item["health"] = "down"
        except (PublicReadError, PolymarketBookError):
            item["health"] = "unusable"
        observations.append(item)
    return {
        "event": "public_reference_probe_completed",
        "observations": observations,
        "mapping_approved": False,
        "shadow_ready": False,
        "order_submission_available": False,
        "blockers": ["mapping_rules_unverified", "susq_feed_and_account_unconnected"],
    }
