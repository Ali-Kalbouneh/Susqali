"""Fixed-host, single-attempt BUY-limit transport for the canary coordinator.

No CLI wires this transport. A caller must bind one original command and supply
an explicit just-before-send authorization check. All uncertain HTTP outcomes
are handed back to the durable coordinator; there are no automatic retries.
"""

import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from susqali.adapters.public_http import _NoRedirect
from susqali.adapters.susq.budget import read_budget
from susqali.execution.dispatch import SubmissionResponse
from susqali.execution.susq_orders import (
    OrderAction,
    PlaceOrderCommand,
    PreparedHttpRequest,
    build_place_order_request,
)
from susqali.operations.secrets import ApiCredential


class OrderTransportError(RuntimeError):
    """Fixed classifications; never forward HTTP bodies or authentication data."""


@dataclass(frozen=True, slots=True, repr=False)
class TournamentOrderTransport:
    credential: ApiCredential
    command: PlaceOrderCommand
    authorize: Callable[[], bool] = field(repr=False)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC), repr=False)

    def __call__(self, request: PreparedHttpRequest) -> SubmissionResponse:
        command = self.command
        if (
            not isinstance(self.credential, ApiCredential)
            or not isinstance(command, PlaceOrderCommand)
            or command.action is not OrderAction.BUY
            or command.limit_price is None
            or command.tournament_id is None
            or re.fullmatch(
                r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", command.tournament_id.value
            )
            is None
            or command.limit_price.cost(command.quantity) > Decimal(100)
        ):
            raise OrderTransportError("order_transport_canary_scope_required")
        try:
            if request != build_place_order_request(command, now=self.clock()):
                raise OrderTransportError("order_transport_request_mismatch")
            budget = read_budget(self.credential)
            if not budget.try_reserve():
                raise OrderTransportError("order_transport_budget_unavailable")
            if self.authorize() is not True:
                raise OrderTransportError("order_transport_not_authorized")
            # The supplied authorization check can perform reads. Verify expiry
            # again afterwards; authorization must also recheck account/feed age.
            if request != build_place_order_request(command, now=self.clock()):
                raise OrderTransportError("order_transport_request_mismatch")
        except Exception:
            raise OrderTransportError("order_transport_preflight_failed") from None
        wire = urllib.request.Request(
            "https://sig.thesuper.market/api/v1/orders",
            data=request.body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.credential.value,
            },
            method="POST",
        )
        opener = urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(wire, timeout=10) as response:
                body = response.read(5_000_001)
                if len(body) > 5_000_000:
                    raise OrderTransportError("order_transport_response_too_large")
                return SubmissionResponse(response.status, body)
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status == 429:
                budget.cooldown()
            return SubmissionResponse(status, b"")
        except (OSError, urllib.error.URLError):
            raise OrderTransportError("order_transport_outcome_uncertain") from None
