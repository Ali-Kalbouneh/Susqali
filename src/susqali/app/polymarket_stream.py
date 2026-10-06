"""Fresh public AL-02 identity check before a bounded market-only subscription."""

import asyncio
import json
from datetime import date

from susqali.adapters.polymarket.discovery import parse_market
from susqali.adapters.polymarket.stream import run_polymarket_stream
from susqali.adapters.public_http import (
    PublicEndpoint,
    PublicHttpTransport,
    PublicReadError,
    PublicTransport,
)
from susqali.adapters.streaming import (
    InvalidationObserver,
    QuoteObserver,
    SourceObserver,
    StreamResult,
    ignore_invalidation,
    ignore_quote,
    ignore_source,
    message_object,
    validate_duration,
)
from susqali.domain.values import MarketKey, Office, Party

_DEFAULT_MARKET = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)


async def probe_polymarket_stream(
    *,
    duration_seconds: int,
    continuous: bool = False,
    transport: PublicTransport | None = None,
    on_quote: QuoteObserver = ignore_quote,
    on_source: SourceObserver = ignore_source,
    on_invalidate: InvalidationObserver = ignore_invalidation,
    market_id: str = "1280801",
    expected_title: str = "Will the Democratic Party win the AL-02 House seat?",
    market: MarketKey = _DEFAULT_MARKET,
    snapshot_refresh_seconds: int | None = None,
) -> StreamResult:
    validate_duration(duration_seconds, continuous=continuous)
    client = transport if transport is not None else PublicHttpTransport()
    response = await asyncio.to_thread(client.get, PublicEndpoint.POLYMARKET_MARKET, market_id)
    if response.status != 200:
        raise PublicReadError("polymarket_metadata_unavailable")
    raw_metadata = message_object(response.body)
    labels = raw_metadata.get("outcomes")
    try:
        valid_labels = isinstance(labels, str) and json.loads(labels) in (
            ["Yes", "No"],
            ["No", "Yes"],
        )
    except ValueError:
        valid_labels = False
    if (
        not valid_labels
        or raw_metadata.get("active") is not True
        or raw_metadata.get("closed") is not False
        or raw_metadata.get("enableOrderBook") is not True
    ):
        raise PublicReadError("polymarket_metadata_unusable")
    metadata = parse_market(response.body)
    if metadata.market_id.value != market_id or metadata.question != expected_title:
        raise PublicReadError("polymarket_metadata_identity_mismatch")
    return await run_polymarket_stream(
        on_quote=on_quote,
        on_source=on_source,
        on_invalidate=on_invalidate,
        token_id=metadata.yes_token_id,
        condition_id=metadata.condition_id,
        sibling_token_id=metadata.no_token_id,
        snapshot_refresh_seconds=snapshot_refresh_seconds,
        market=market,
        duration_seconds=duration_seconds,
        continuous=continuous,
        book_transport=(
            (
                transport
                if transport is not None
                else PublicHttpTransport(timeout_seconds=3, attempts=1)
            )
            if continuous
            else None
        ),
    )
