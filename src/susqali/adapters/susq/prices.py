"""Tournament-scoped discovery prices; never executable depth or source freshness."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from susqali.adapters.public_http import PublicResponse
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.http import bulk_prices_url
from susqali.adapters.susq.readonly import (
    SusqContractError,
    _load,
    _obj,
    _optional_decimal,
)


@dataclass(frozen=True, slots=True)
class DiscoveryPrice:
    exchange_id: str
    market_id: str
    option: str | None
    latest: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    spread: Decimal | None


class PriceReader(Protocol):
    def get_prices(self, exchange_ids: tuple[str, ...], tournament_id: str) -> PublicResponse: ...


def read_competition_prices(
    reader: PriceReader, catalog: TournamentCatalog, tournament_id: str
) -> tuple[DiscoveryPrice, ...]:
    """Read every known exchange in <=100-ID batches, rejecting partial coverage.

    Bulk quotes have no engine capture clock or depth. They may prioritize book
    validation but must never refresh a canonical trading quote or clear a gap.
    The sweep is not an atomic cross-market snapshot.
    """
    expected = {
        exchange.exchange_id.value: (market.market_id.value, exchange.option)
        for market in catalog.markets
        for exchange in market.exchanges
    }
    identifiers = tuple(expected)
    if (
        not identifiers
        or len(identifiers) > 20000
        or len(identifiers) != sum(len(market.exchanges) for market in catalog.markets)
    ):
        raise SusqContractError("bulk_prices_catalog_invalid")
    prices: list[DiscoveryPrice] = []
    for offset in range(0, len(identifiers), 100):
        requested = identifiers[offset : offset + 100]
        bulk_prices_url(requested, tournament_id)
        response = reader.get_prices(requested, tournament_id)
        if response.status != 200:
            raise SusqContractError("bulk_prices_unavailable")
        body = _obj(_load(response.body))
        rows = body.get("data")
        if (
            set(body) != {"data", "missingIds"}
            or body["missingIds"] != []
            or not isinstance(rows, list)
            or len(rows) != len(requested)
        ):
            raise SusqContractError("bulk_prices_incomplete")
        for identifier, value in zip(requested, rows, strict=True):
            row = _obj(value)
            market_id, option = expected[identifier]
            if (
                set(row)
                != {
                    "exchangeId",
                    "marketId",
                    "option",
                    "latestPrice",
                    "bestBid",
                    "bestAsk",
                    "spread",
                }
                or row["exchangeId"] != identifier
                or row["marketId"] != market_id
                or row["option"] != option
            ):
                raise SusqContractError("bulk_prices_identity_mismatch")
            latest, bid, ask, spread = (
                _optional_decimal(row[name], probability=True)
                for name in ("latestPrice", "bestBid", "bestAsk", "spread")
            )
            if (bid is not None and ask is not None and (bid > ask or spread != ask - bid)) or (
                (bid is None or ask is None) and spread is not None
            ):
                raise SusqContractError("bulk_prices_inconsistent")
            prices.append(DiscoveryPrice(identifier, market_id, option, latest, bid, ask, spread))
    return tuple(prices)
