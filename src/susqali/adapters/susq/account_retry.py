"""Bound transient scoped account GET failures; never retry orders or invalid data."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from susqali.adapters.public_http import PublicReadError, PublicResponse
from susqali.adapters.susq.http import TournamentEndpoint


class AccountGetReader(Protocol):
    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse: ...


@dataclass(frozen=True, slots=True, repr=False)
class RetryingAccountReads:
    reader: AccountGetReader
    sleeper: Callable[[float], None] = field(default=time.sleep, repr=False)

    def get(
        self,
        endpoint: TournamentEndpoint,
        slug: str,
        market_id: str | None = None,
        *,
        tournament_id: str | None = None,
        cursor: str | None = None,
    ) -> PublicResponse:
        if (
            endpoint
            not in (
                TournamentEndpoint.INFO,
                TournamentEndpoint.POSITIONS,
                TournamentEndpoint.ORDERS,
                TournamentEndpoint.FILLS,
                TournamentEndpoint.TRANSACTIONS,
                TournamentEndpoint.COLLATERAL,
            )
            or market_id is not None
        ):
            raise PublicReadError("account_retry_scope_invalid")
        for attempt in range(3):
            try:
                response = self.reader.get(
                    endpoint, slug, tournament_id=tournament_id, cursor=cursor
                )
            except PublicReadError as exc:
                if str(exc) != "network_unavailable" or attempt == 2:
                    raise
            else:
                # A 429 requires a minute of cooldown, which cannot fit inside
                # the account probe's 30-second consistency window. Stop it.
                if response.status not in (500, 502, 503, 504) or attempt == 2:
                    return response
            self.sleeper(attempt + 1)
        raise AssertionError("unreachable bounded read retry")
