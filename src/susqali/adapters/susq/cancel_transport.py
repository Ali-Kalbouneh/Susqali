"""One explicitly authorized, fixed-host DELETE; no retries or startup wiring."""

import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field

from susqali.adapters.public_http import _NoRedirect
from susqali.adapters.susq.budget import read_budget
from susqali.domain.values import Identifier
from susqali.execution.dispatch import SubmissionResponse
from susqali.execution.susq_orders import PreparedHttpRequest, build_cancel_order_request
from susqali.operations.secrets import ApiCredential


class CancellationTransportError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True, repr=False)
class TournamentCancellationTransport:
    credential: ApiCredential
    order_id: Identifier
    tournament_id: Identifier
    authorize: Callable[[], bool] = field(repr=False)

    def __call__(self, request: PreparedHttpRequest) -> SubmissionResponse:
        try:
            if (
                not isinstance(self.credential, ApiCredential)
                or not isinstance(self.order_id, Identifier)
                or re.fullmatch(r"[0-9]{1,19}", self.order_id.value) is None
                or not 0 < int(self.order_id.value) < 2**63
                or not isinstance(self.tournament_id, Identifier)
                or re.fullmatch(
                    r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", self.tournament_id.value
                )
                is None
                or request != build_cancel_order_request(self.order_id)
            ):
                raise CancellationTransportError("cancellation_scope_or_request_invalid")
            budget = read_budget(self.credential)
            if not budget.try_reserve() or self.authorize() is not True:
                raise CancellationTransportError(
                    "cancellation_not_authorized_or_budget_unavailable"
                )
        except Exception:
            raise CancellationTransportError("cancellation_preflight_failed") from None
        # The documented order ID determines context. The mandatory gate must
        # bind it to the retained original tournament order before this call.
        wire = urllib.request.Request(
            "https://sig.thesuper.market/api/v1" + request.path,
            headers={
                "Accept": "application/json",
                "Authorization": "Bearer " + self.credential.value,
            },
            method="DELETE",
        )
        opener = urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(wire, timeout=10) as response:
                body = response.read(5_000_001)
                if len(body) > 5_000_000:
                    raise CancellationTransportError("cancellation_response_too_large")
                return SubmissionResponse(response.status, body)
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status == 429:
                budget.cooldown()
            return SubmissionResponse(status, b"")
        except (OSError, urllib.error.URLError):
            raise CancellationTransportError("cancellation_outcome_uncertain") from None
