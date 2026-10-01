"""Explicit bounded AL-02 Democratic market-data pilot; no mapping approval."""

import asyncio
from datetime import date

from susqali.adapters.kalshi.auth import KalshiCredentials
from susqali.adapters.kalshi.stream import run_kalshi_stream
from susqali.adapters.streaming import validate_duration
from susqali.adapters.susq.stream import run_susq_stream
from susqali.app.polymarket_stream import probe_polymarket_stream
from susqali.domain.values import MarketKey, Office, Party
from susqali.operations.secrets import load_aws_api_credential, load_aws_secret_text


async def probe_streams(
    *, secret_name: str, profile: str, region: str, duration_seconds: int
) -> dict[str, object]:
    validate_duration(duration_seconds)
    reference = dict(secret_name=secret_name, profile=profile, region=region)
    key_id = await asyncio.to_thread(
        load_aws_secret_text, **reference, field_name="Kalshi_API_KEY_ID"
    )
    pem = await asyncio.to_thread(
        load_aws_secret_text, **reference, field_name="Kalshi_API_PRIVATE_KEY"
    )
    kalshi = KalshiCredentials.from_pem(key_id, pem)
    susq = await asyncio.to_thread(
        load_aws_api_credential, **reference, field_name="Susquehanna_API_KEY_ID"
    )
    market = MarketKey(date(2026, 11, 3), Office.HOUSE, "AL", "02", Party.DEMOCRATIC)
    results = await asyncio.gather(
        run_kalshi_stream(
            kalshi, ticker="KXHOUSERACE-AL02-26-D", market=market, duration_seconds=duration_seconds
        ),
        run_susq_stream(
            susq,
            slug="midterm-elections",
            market_id="318",
            expected_title="Will the Democratic Party win the AL-02 House race?",
            market=market,
            duration_seconds=duration_seconds,
        ),
        probe_polymarket_stream(duration_seconds=duration_seconds),
    )
    return {
        "event": "readonly_stream_probe_completed",
        "streams": [result.summary() for result in results],
        "scope": "AL-02 Democratic pilot; tournament market channel only",
        "shadow_ready": False,
        "mapping_approved": False,
        "order_submission_available": False,
    }
