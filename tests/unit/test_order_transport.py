import io
import urllib.error
from dataclasses import replace
from datetime import timedelta
from email.message import Message
from types import SimpleNamespace
from typing import Any

import pytest

from susqali.adapters.susq.budget import ReadBudget
from susqali.adapters.susq.order_transport import OrderTransportError, TournamentOrderTransport
from susqali.domain.values import Identifier, Quantity
from susqali.execution.susq_orders import (
    OrderAction,
    PreparedHttpRequest,
    build_place_order_request,
)
from susqali.operations.secrets import ApiCredential
from tests.integration.test_durable_order_recovery import T0, command
from tests.unit.test_tournament_transport import Reply


@pytest.fixture
def budget(monkeypatch: pytest.MonkeyPatch) -> ReadBudget:
    result = ReadBudget(clock=lambda: 1)
    monkeypatch.setattr("susqali.adapters.susq.order_transport.read_budget", lambda _: result)
    return result


@pytest.mark.parametrize("sale", [False, True])
def test_fixed_post_preserves_bytes_and_hides_credentials(
    monkeypatch: pytest.MonkeyPatch, budget: ReadBudget, sale: bool
) -> None:
    cmd = replace(command(), action=OrderAction.SELL if sale else OrderAction.BUY)
    prepared = build_place_order_request(cmd, now=T0)
    calls: list[str] = []

    def authorize() -> bool:
        calls.append("authorize")
        assert len(budget.requests) == 1
        return True

    def open_request(request: Any, *, timeout: int) -> Reply:
        assert calls == ["authorize"]
        assert request.full_url == "https://sig.thesuper.market/api/v1/orders"
        assert request.get_method() == "POST" and timeout == 10
        assert request.data == prepared.body
        assert request.get_header("Authorization") == "Bearer synthetic-order-test"
        assert request.get_header("Content-type") == "application/json"
        calls.append("send")
        return Reply(b"{}")

    def opener(handler: Any) -> Any:
        assert type(handler).__name__ == "_NoRedirect"
        return SimpleNamespace(open=open_request)

    monkeypatch.setattr("urllib.request.build_opener", opener)
    transport = TournamentOrderTransport(
        ApiCredential("synthetic-order-test"), cmd, authorize, clock=lambda: T0, allow_sales=sale
    )
    result = transport(prepared)
    assert result.status == 200 and result.body == b"{}" and calls == ["authorize", "send"]
    assert "synthetic-order-test" not in repr(transport)


@pytest.mark.parametrize("fault", ["action", "market", "scope", "amount", "credential"])
def test_unsupported_scope_cannot_open_network(
    monkeypatch: pytest.MonkeyPatch, budget: ReadBudget, fault: str
) -> None:
    cmd = command()
    credential = ApiCredential("synthetic")
    if fault == "action":
        cmd = replace(cmd, action=OrderAction.SELL)
    elif fault == "market":
        cmd = replace(cmd, limit_price=None)
    elif fault == "scope":
        cmd = replace(cmd, tournament_id=Identifier("unscoped"))
    elif fault == "amount":
        cmd = replace(cmd, quantity=Quantity(239))
    else:
        credential = "invalid"  # type: ignore[assignment]
    prepared = build_place_order_request(cmd, now=T0)
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: pytest.fail("network opened"))
    with pytest.raises(OrderTransportError, match="canary_scope_required"):
        TournamentOrderTransport(credential, cmd, lambda: True, clock=lambda: T0)(prepared)
    assert not budget.requests


@pytest.mark.parametrize(
    "fault", ["body", "method", "auth_false", "auth_raises", "budget", "expiry"]
)
def test_preflight_failure_is_private_and_never_sends(
    monkeypatch: pytest.MonkeyPatch,
    budget: ReadBudget,
    fault: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cmd = command()
    if fault == "expiry":
        cmd = replace(cmd, expiration_at=T0 + timedelta(seconds=1))
    prepared = build_place_order_request(cmd, now=T0)
    if fault == "body":
        prepared = replace(prepared, body=b"{}")
    elif fault == "method":
        prepared = PreparedHttpRequest("DELETE", "/orders/1", (), None)
    elif fault == "budget":
        budget.blocked_until = 61

    def authorize() -> bool:
        if fault == "auth_raises":
            raise RuntimeError("private token")
        return fault != "auth_false"

    ticks = iter((T0, T0 + timedelta(seconds=2)))
    clock = (lambda: next(ticks)) if fault == "expiry" else lambda: T0
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: pytest.fail("network opened"))
    with pytest.raises(OrderTransportError, match="preflight_failed") as caught:
        TournamentOrderTransport(ApiCredential("synthetic"), cmd, authorize, clock=clock)(prepared)
    assert "private" not in str(caught.value)
    assert "order_transport_preflight_refused" in caplog.text
    assert "private token" not in caplog.text


@pytest.mark.parametrize("status", [301, 400, 401, 403, 409, 429, 500, 502, 503])
def test_http_errors_are_not_retried_and_private_body_is_closed(
    monkeypatch: pytest.MonkeyPatch,
    budget: ReadBudget,
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    body = io.BytesIO(b"private account and secret information")
    calls = 0

    def unavailable(*_: Any, **__: Any) -> Reply:
        nonlocal calls
        calls += 1
        raise urllib.error.HTTPError(
            "https://sig.thesuper.market", status, "private", Message(), body
        )

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=unavailable))
    cmd = command()
    result = TournamentOrderTransport(
        ApiCredential("synthetic"), cmd, lambda: True, clock=lambda: T0
    )(build_place_order_request(cmd, now=T0))
    assert result.status == status and result.body == b"" and body.closed and calls == 1
    assert budget.blocked_until == (61 if status == 429 else 0)
    assert f"status={status} code=unclassified" in caplog.text
    assert "private account" not in caplog.text


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (
            b'{"error":{"code":"TERMS_NOT_ACKNOWLEDGED","message":"private token"}}',
            "TERMS_NOT_ACKNOWLEDGED",
        ),
        (b'{"error":{"code":"VALIDATION_ERROR"}}', "VALIDATION_ERROR"),
        (b'{"error":{"code":"private-token"}}', "unclassified"),
        (b'{"error":{"code":[]}}', "unclassified"),
        (b"[]", "unclassified"),
        (b'{"error":null}', "unclassified"),
        (b'{"error":{}}', "unclassified"),
    ],
)
def test_http_diagnostics_expose_only_documented_codes(
    monkeypatch: pytest.MonkeyPatch,
    budget: ReadBudget,
    caplog: pytest.LogCaptureFixture,
    raw: bytes,
    code: str,
) -> None:
    body = io.BytesIO(raw)

    def fail(*_: Any, **__: Any) -> Reply:
        raise urllib.error.HTTPError("https://sig.thesuper.market", 403, "private", Message(), body)

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=fail))
    cmd = command()
    result = TournamentOrderTransport(
        ApiCredential("synthetic"), cmd, lambda: True, clock=lambda: T0
    )(build_place_order_request(cmd, now=T0))
    assert result.status == 403 and result.body == b"" and body.closed
    assert f"status=403 code={code}" in caplog.text
    assert "private" not in caplog.text


@pytest.mark.parametrize("fault", ["network", "oversize"])
def test_network_and_large_response_fail_closed(
    monkeypatch: pytest.MonkeyPatch, budget: ReadBudget, fault: str
) -> None:
    def open_request(*_: Any, **__: Any) -> Reply:
        if fault == "network":
            raise OSError("private authentication details")
        return Reply(b"x" * 5_000_001)

    monkeypatch.setattr(
        "urllib.request.build_opener", lambda *_: SimpleNamespace(open=open_request)
    )
    cmd = command()
    with pytest.raises(OrderTransportError) as caught:
        TournamentOrderTransport(ApiCredential("synthetic"), cmd, lambda: True, clock=lambda: T0)(
            build_place_order_request(cmd, now=T0)
        )
    assert "private" not in str(caught.value)


def test_write_budget_never_waits_for_capacity_cooldown_or_reader_lock() -> None:
    budget = ReadBudget(clock=lambda: 1, sleeper=lambda _: pytest.fail("write budget slept"))
    assert all(budget.try_reserve() for _ in range(80))
    assert not budget.try_reserve() and len(budget.requests) == 80
    budget.clock = lambda: 62
    assert budget.try_reserve() and len(budget.requests) == 1
    budget.cooldown()
    assert not budget.try_reserve()
    budget.clock = lambda: 123
    budget.lock.acquire()
    try:
        assert not budget.try_reserve()
    finally:
        budget.lock.release()
    assert budget.try_reserve()
