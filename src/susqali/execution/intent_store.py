"""Private write-ahead order commands and replayed lifecycle, without send authority."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Context, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

from susqali.adapters.susq.expiry import ExpiryWitness
from susqali.adapters.susq.order_reads import (
    OrderFillRecord,
    OrderReadWitness,
    parse_order_detail,
    parse_order_fills,
)
from susqali.adapters.susq.readonly import _load
from susqali.adapters.susq.receipts import (
    CancellationReceipt,
    PlacementReceipt,
    parse_cancellation_receipt,
    parse_placement_receipt,
)
from susqali.domain.values import (
    Identifier,
    Price,
    Quantity,
    decoded_fill_quantity,
    encoded_fill_quantity,
    fill_quantity,
    utc,
)
from susqali.execution.cash_admission import (
    CashAdmission,
    CashAdmissionLimits,
    assess_cash_admission,
)
from susqali.execution.economic_history import history_rows
from susqali.execution.orders import (
    OrderEvent,
    OrderEventKind,
    OrderFill,
    OrderState,
    OrderStatus,
    VenueOrderSnapshot,
    reconcile_order,
    transition_order,
)
from susqali.execution.state_store import (
    SQLiteStateStore,
    StateStoreError,
    StoredSnapshot,
    _decode,
    _payload,
)
from susqali.execution.susq_orders import (
    IdempotencyKey,
    OrderAction,
    PlaceOrderCommand,
    build_place_order_request,
)
from susqali.risk.portfolio import ContractSide
from susqali.storage.source import exact_json


class IntentStoreError(RuntimeError):
    """Fixed classifications; never include commands, IDs or private wire bodies."""


@dataclass(frozen=True, slots=True, repr=False)
class IntentProvenance:
    decision_id: Identifier
    configuration_hash: str
    mapping_hash: str
    model_hash: str
    account_revision: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.decision_id, Identifier)
            or any(
                not isinstance(v, str) or re.fullmatch("[a-f0-9]{64}", v) is None
                for v in (self.configuration_hash, self.mapping_hash, self.model_hash)
            )
            or type(self.account_revision) is not int
            or self.account_revision < 1
        ):
            raise IntentStoreError("intent_provenance_invalid")


@dataclass(frozen=True, slots=True, repr=False)
class DurableIntent:
    revision: int
    command: PlaceOrderCommand
    provenance: IntentProvenance
    prepared_at: datetime
    updated_at: datetime
    state: OrderState
    placement_receipt: PlacementReceipt | None = None
    cancellation_receipt: CancellationReceipt | None = None
    expiry_witness: ExpiryWitness | None = None
    cash_admission: CashAdmission | None = None
    abandoned_before_submission: bool = False

    @property
    def unsent_abandonment_verified(self) -> bool:
        """Structural check; durable authority comes from replay of the CAS event."""
        return (
            self.abandoned_before_submission is True
            and self.state.status is OrderStatus.REJECTED
            and self.state.venue_order_id is None
            and not self.state.fills
            and self.state.accepted_quantity is None
            and self.cash_admission is not None
            and self.placement_receipt is None
            and self.cancellation_receipt is None
            and self.expiry_witness is None
        )


def _read_cash_admission(
    connection: sqlite3.Connection,
    data: dict[str, Any],
    intents: tuple[DurableIntent, ...],
    command: PlaceOrderCommand,
    provenance: IntentProvenance,
    at: datetime,
) -> CashAdmission:
    if (
        set(data) != {"account_revision", "account_sha256", "limits", "fee_reserve"}
        or type(data["account_revision"]) is not int
        or data["account_revision"] != provenance.account_revision
        or not isinstance(data["account_sha256"], str)
        or not isinstance(data["fee_reserve"], str)
        or not isinstance(data["limits"], dict)
        or set(data["limits"])
        not in (
            {"order", "gross", "minimum"},
            {"order", "gross", "minimum", "outstanding"},
            {"order", "gross", "minimum", "sales"},
            {"order", "gross", "minimum", "outstanding", "sales"},
        )
        or any(not isinstance(amount, str) for amount in data["limits"].values())
        or ("sales" in data["limits"] and data["limits"]["sales"] != "true")
        or (
            "outstanding" in data["limits"]
            and re.fullmatch(r"[1-9][0-9]{0,4}", data["limits"]["outstanding"]) is None
        )
    ):
        raise IntentStoreError("intent_cash_schema_invalid")
    row = connection.execute(
        "SELECT revision,source_id,payload,sha256 FROM account_snapshots WHERE revision=?",
        (data["account_revision"],),
    ).fetchone()
    economic = connection.execute(
        "SELECT payload,sha256 FROM account_economic_witnesses WHERE revision=?",
        (data["account_revision"],),
    ).fetchone()
    scope = connection.execute(
        "SELECT scope FROM account_proof_scopes WHERE revision=?", (data["account_revision"],)
    ).fetchone()
    if (
        row is None
        or economic is None
        or scope is None
        or scope[0] not in ("linked_one_side_purchase_budget", "linked_cash_trades")
        or (command.action is OrderAction.SELL and scope[0] != "linked_cash_trades")
        or hashlib.sha256(bytes(row[2])).hexdigest() != row[3]
        or row[3] != data["account_sha256"]
        or hashlib.sha256(bytes(economic[0])).hexdigest() != economic[1]
        or command.tournament_id is None
        or history_rows(bytes(economic[0]))[0] != command.tournament_id.value
    ):
        raise IntentStoreError("intent_cash_account_evidence_invalid")
    account = StoredSnapshot(row[0], row[1], _decode(bytes(row[2])))
    limits = CashAdmissionLimits(
        Decimal(data["limits"]["order"]),
        Decimal(data["limits"]["gross"]),
        Decimal(data["limits"]["minimum"]),
        maximum_outstanding_orders=(
            int(data["limits"]["outstanding"]) if "outstanding" in data["limits"] else None
        ),
        allow_sales=data["limits"].get("sales") == "true",
    )
    return assess_cash_admission(
        account, row[3], intents, command, limits, Decimal(data["fee_reserve"]), at=at
    )


def _command(command: PlaceOrderCommand) -> dict[str, Any]:
    return {
        "key": command.idempotency_key.value,
        "exchange": command.exchange_id.value,
        "side": command.side.value,
        "action": command.action.value,
        "quantity": command.quantity.units,
        "price_ticks": command.limit_price.ticks if command.limit_price else None,
        "expiration": command.expiration_at.isoformat() if command.expiration_at else None,
        "tournament": command.tournament_id.value if command.tournament_id else None,
    }


def _read_command(value: dict[str, Any]) -> PlaceOrderCommand:
    command = PlaceOrderCommand(
        IdempotencyKey(value["key"]),
        Identifier(value["exchange"]),
        ContractSide(value["side"]),
        OrderAction(value["action"]),
        Quantity(value["quantity"]),
        Price(value["price_ticks"]) if value["price_ticks"] is not None else None,
        utc(datetime.fromisoformat(value["expiration"])) if value["expiration"] else None,
        Identifier(value["tournament"]) if value["tournament"] else None,
    )
    if _command(command) != value:
        raise IntentStoreError("intent_command_invalid")
    return command


def _provenance(value: IntentProvenance) -> dict[str, Any]:
    return {
        "decision_id": value.decision_id.value,
        "configuration_hash": value.configuration_hash,
        "mapping_hash": value.mapping_hash,
        "model_hash": value.model_hash,
        "account_revision": value.account_revision,
    }


def _event(value: OrderEvent) -> dict[str, Any]:
    return {
        "kind": value.kind.value,
        "quantity": encoded_fill_quantity(value.fill_quantity) if value.fill_quantity else None,
        "venue_id": value.venue_order_id.value if value.venue_order_id else None,
        "fill_id": value.fill_id.value if value.fill_id else None,
    }


def _read_event(value: dict[str, Any]) -> OrderEvent:
    event = OrderEvent(
        OrderEventKind(value["kind"]),
        decoded_fill_quantity(value["quantity"]) if value["quantity"] is not None else None,
        Identifier(value["venue_id"]) if value["venue_id"] is not None else None,
        Identifier(value["fill_id"]) if value["fill_id"] is not None else None,
    )
    if value != _event(event):
        raise IntentStoreError("intent_event_invalid")
    if event.venue_order_id is not None and (
        re.fullmatch(r"[1-9][0-9]{0,18}", event.venue_order_id.value) is None
        or int(event.venue_order_id.value) >= 2**63
    ):
        raise IntentStoreError("intent_venue_id_invalid")
    return event


def _witness(value: OrderReadWitness) -> dict[str, Any]:
    order = value.order
    return {
        "checked_at": utc(value.checked_at).isoformat(),
        "order": {
            "id": order.order_id,
            "exchangeId": order.exchange_id.value,
            "side": order.side,
            "action": order.action,
            "quantity": order.reported_quantity,
            "priceLimit": order.price,
            "open": order.open,
            "createdAt": order.created_at.isoformat(),
            "expirationDate": order.expires_at.isoformat() if order.expires_at else None,
            "tournamentId": order.tournament_id,
            **(
                {
                    "terminalReasonCode": order.terminal_reason,
                    "quantityFilled": order.terminal_filled,
                }
                if order.terminal_reason is not None
                else {}
            ),
        },
        "fills": {
            "orderId": order.order_id,
            "exchangeId": order.exchange_id.value,
            "tournamentId": order.tournament_id,
            "data": [
                {
                    "id": f.fill_id,
                    "price": f.price,
                    "quantity": f.signed_quantity,
                    "side": f.side,
                    "filledAt": f.filled_at.isoformat(),
                }
                for f in value.fills
            ],
            "pagination": {"limit": 200, "hasMore": False, "nextCursor": None},
            "coverage": {"complete": True, "projectedThroughSequence": value.projection_sequence},
            "totalQuantityFilled": value.signed_total,
            "avgFillPrice": value.average_price,
        },
    }


def _read_witness(
    value: dict[str, Any], command: PlaceOrderCommand, venue_id: Identifier
) -> OrderReadWitness:
    if set(value) != {"checked_at", "order", "fills"} or command.tournament_id is None:
        raise IntentStoreError("intent_witness_invalid")
    order_id = int(venue_id.value)
    order = parse_order_detail(
        exact_json(value["order"]).encode(),
        order_id=order_id,
        tournament_id=command.tournament_id.value,
    )
    rows = value["fills"]["data"]
    if not isinstance(rows, list) or len(rows) > 10000:
        raise IntentStoreError("intent_witness_invalid")
    fills: list[OrderFillRecord] = []
    for start in range(0, max(1, len(rows)), 200):
        part = dict(value["fills"], data=rows[start : start + 200])
        page = parse_order_fills(
            exact_json(part).encode(),
            order_id=order_id,
            tournament_id=command.tournament_id.value,
        )
        fills.extend(page.fills)
    if len({f.fill_id for f in fills}) != len(fills):
        raise IntentStoreError("intent_duplicate_fill_id")
    result = OrderReadWitness(
        order,
        tuple(fills),
        page.signed_total,
        page.average_price,
        page.projection_sequence,
        utc(datetime.fromisoformat(value["checked_at"])),
    )
    if _witness(result) != value:
        raise IntentStoreError("intent_witness_invalid")
    return result


def recovery_snapshot(
    intent: DurableIntent, witness: OrderReadWitness, *, at: datetime
) -> VenueOrderSnapshot | None:
    """Known-ID BUY-limit recovery only. Closed partials and lost identities stay unresolved."""
    at = utc(at)
    command, state, order = intent.command, intent.state, witness.order
    if state.status not in (OrderStatus.UNKNOWN, OrderStatus.RECONCILIATION_REQUIRED):
        raise IntentStoreError("intent_recovery_not_unresolved")
    if state.venue_order_id is None:
        return None
    witness = _read_witness(_witness(witness), command, state.venue_order_id)
    order = witness.order
    if (at - utc(witness.checked_at)).total_seconds() < 0 or at - utc(
        witness.checked_at
    ) > timedelta(seconds=5):
        raise IntentStoreError("intent_witness_stale")
    if (
        command.action not in (OrderAction.BUY, OrderAction.SELL)
        or command.limit_price is None
        or command.tournament_id is None
        or order.tournament_id != command.tournament_id.value
        or str(order.order_id) != state.venue_order_id.value
        or order.exchange_id != command.exchange_id
        or order.side != command.side.value
        or order.action != command.action.value
        or order.price != command.limit_price.decimal()
        or (
            order.expires_at != command.expiration_at
            and (
                command.expiration_at is None
                or order.expires_at
                != command.expiration_at.replace(
                    microsecond=command.expiration_at.microsecond // 1000 * 1000
                )
            )
        )
        or order.created_at < intent.prepared_at
        or order.created_at > witness.checked_at
    ):
        raise IntentStoreError("intent_order_mismatch_or_unsupported")
    with localcontext(Context(prec=80)):
        total = sum((f.signed_quantity for f in witness.fills), Decimal(0))
        if total != witness.signed_total:
            raise IntentStoreError("intent_fill_total_mismatch")
        fills = []
        weighted = Decimal(0)
        for fill in witness.fills:
            quantity = fill.signed_quantity.copy_abs()
            if (
                fill.side != command.side.value
                or (fill.signed_quantity > 0) != (fill.side == "yes")
                or quantity == 0
                or fill.price is None
                or not 0 <= fill.price <= 1
                or fill.filled_at < order.created_at
                or fill.filled_at > witness.checked_at
            ):
                raise IntentStoreError("intent_fill_unsupported")
            effective = fill.price if fill.side == "yes" else 1 - fill.price
            if (
                command.action is OrderAction.BUY and effective > command.limit_price.decimal()
            ) or (command.action is OrderAction.SELL and effective < command.limit_price.decimal()):
                raise IntentStoreError("intent_fill_limit_conflict")
            fills.append(OrderFill(Identifier(str(fill.fill_id)), fill_quantity(quantity)))
            weighted += fill.signed_quantity * fill.price
        if (total == 0 and witness.average_price is not None) or (
            total != 0
            and (witness.average_price is None or weighted != total * witness.average_price)
        ):
            raise IntentStoreError("intent_fill_average_mismatch")
        amount = total.copy_abs()
        executable = state.executable_quantity.units
        if order.terminal_filled is not None and order.terminal_filled != amount:
            raise IntentStoreError("intent_terminal_fill_conflict")
        if amount > executable:
            raise IntentStoreError("intent_fill_quantity_conflict")
        if (order.open and order.reported_quantity + amount > executable) or (
            not order.open and not amount <= order.reported_quantity <= executable
        ):
            raise IntentStoreError("intent_reported_quantity_conflict")
        if intent.expiry_witness is not None:
            expiry = intent.expiry_witness
            if (
                expiry.order != order
                or expiry.checked_at > witness.checked_at
                or order.expires_at is None
                or order.expires_at > expiry.checked_at
                or intent.cancellation_receipt is not None
                or (
                    intent.placement_receipt is not None
                    and intent.placement_receipt.terminal_reason is not None
                )
            ):
                raise IntentStoreError("intent_expiry_witness_conflict")
            if amount < executable:
                return VenueOrderSnapshot(
                    state.order_id,
                    True,
                    OrderStatus.EXPIRED,
                    fill_quantity(amount),
                    state.venue_order_id,
                    tuple(fills),
                )
        if order.open:
            if intent.cancellation_receipt is not None or (
                intent.placement_receipt is not None
                and intent.placement_receipt.terminal_reason is not None
            ):
                return None
            if amount == executable:
                raise IntentStoreError("intent_open_full_fill_conflict")
            if order.expires_at is not None and order.expires_at <= witness.checked_at:
                return None
            status = OrderStatus.PARTIALLY_FILLED if amount else OrderStatus.ACKNOWLEDGED
        elif amount == executable:
            status = OrderStatus.FILLED
        elif (
            order.terminal_reason in ("UserRequested", "SelfTradePrevented")
            and order.terminal_filled == amount
        ):
            # Stable scoped engine reason plus complete matching fills proves
            # cancellation even if the DELETE response was lost.
            status = OrderStatus.CANCELLED
        elif intent.cancellation_receipt is not None:
            if intent.cancellation_receipt.received_at > witness.checked_at:
                raise IntentStoreError("intent_cancellation_witness_stale")
            status = OrderStatus.CANCELLED
        elif (
            intent.placement_receipt is not None
            and intent.placement_receipt.terminal_reason == "SelfTradePrevented"
        ):
            if intent.placement_receipt.received_at > witness.checked_at:
                raise IntentStoreError("intent_placement_terminal_witness_stale")
            status = OrderStatus.CANCELLED
        else:
            return None
    return VenueOrderSnapshot(
        state.order_id, True, status, fill_quantity(amount), state.venue_order_id, tuple(fills)
    )


class SQLiteIntentStore:
    """Single-writer WAL journal. Replay verifies every link and lifecycle transition.

    Checksums detect accidental corruption; they are not an authenticated external
    anchor and cannot detect a removed committed suffix. Registration asserts caller
    risk provenance, not verified approval or permission to send a request.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        if str(path) in ("", ":memory:") or self.path.is_symlink():
            raise IntentStoreError("intent_path_invalid")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not self.path.exists():
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            self.path.chmod(0o600)
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS order_intent_events "
                    "(revision INTEGER PRIMARY KEY, previous_sha TEXT NOT NULL, "
                    "sha TEXT NOT NULL, payload BLOB NOT NULL)"
                )
        except (OSError, sqlite3.Error):
            raise IntentStoreError("intent_store_unavailable") from None

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            connection.execute("PRAGMA synchronous=FULL")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def _replay(
        self, connection: sqlite3.Connection
    ) -> tuple[dict[str, DurableIntent], dict[str, tuple[bytes, DurableIntent]], str, int]:
        states: dict[str, DurableIntent] = {}
        sources: dict[str, tuple[bytes, DurableIntent]] = {}
        keys: set[str] = set()
        previous = "0" * 64
        revision = 0
        for seq, link, digest, raw in connection.execute(
            "SELECT revision,previous_sha,sha,payload FROM order_intent_events "
            "ORDER BY revision LIMIT 10001"
        ):
            payload = bytes(raw)
            if (
                seq != revision + 1
                or seq > 10000
                or link != previous
                or digest != _digest(seq, link, payload)
            ):
                raise IntentStoreError("intent_journal_integrity_failure")
            value = _load(payload)
            if (
                not isinstance(value, dict)
                or set(value) != {"source", "local_id", "at", "expected", "kind", "data"}
                or exact_json(value).encode() != payload
            ):
                raise IntentStoreError("intent_journal_schema_invalid")
            local_id = Identifier(value["local_id"])
            source = Identifier(value["source"]).value
            at = utc(datetime.fromisoformat(value["at"]))
            prior = states.get(local_id.value)
            if (
                source in sources
                or type(value["expected"]) is not int
                or value["expected"] != (prior.revision if prior else 0)
            ):
                raise IntentStoreError("intent_journal_revision_conflict")
            if prior and at < prior.updated_at:
                raise IntentStoreError("intent_event_time_regression")
            data = value["data"]
            if value["kind"] in ("register", "register_cash") and prior is None:
                if any(
                    item.state.status
                    in (
                        OrderStatus.SUBMITTED,
                        OrderStatus.CANCEL_REQUESTED,
                        OrderStatus.UNKNOWN,
                        OrderStatus.RECONCILIATION_REQUIRED,
                    )
                    for item in states.values()
                ):
                    raise IntentStoreError("intent_unresolved_order_blocks_registration")
                command = _read_command(data["command"])
                provenance = IntentProvenance(
                    Identifier(data["provenance"]["decision_id"]),
                    data["provenance"]["configuration_hash"],
                    data["provenance"]["mapping_hash"],
                    data["provenance"]["model_hash"],
                    data["provenance"]["account_revision"],
                )
                if (
                    set(data)
                    != (
                        {"command", "provenance", "cash"}
                        if value["kind"] == "register_cash"
                        else {"command", "provenance"}
                    )
                    or data["provenance"] != _provenance(provenance)
                    or command.idempotency_key.value in keys
                    or command.tournament_id is None
                    or re.fullmatch(
                        r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", command.tournament_id.value
                    )
                    is None
                ):
                    raise IntentStoreError("intent_registration_conflict")
                build_place_order_request(command, now=at)
                keys.add(command.idempotency_key.value)
                state = transition_order(
                    OrderState(local_id, command.quantity), OrderEvent(OrderEventKind.APPROVE_RISK)
                )
                cash = (
                    _read_cash_admission(
                        connection, data["cash"], tuple(states.values()), command, provenance, at
                    )
                    if value["kind"] == "register_cash"
                    else None
                )
                current = DurableIntent(
                    seq, command, provenance, at, at, state, cash_admission=cash
                )
            elif prior is not None and value["kind"] in (
                "abandon_unsent",
                "abandon_claimed_unsent",
            ):
                claimed = value["kind"] == "abandon_claimed_unsent"
                if (
                    data != ({"claim_revision": prior.revision} if claimed else {})
                    or prior.cash_admission is None
                    or prior.state.status
                    is not (OrderStatus.SUBMITTED if claimed else OrderStatus.RISK_APPROVED)
                    or prior.state.venue_order_id is not None
                    or prior.placement_receipt is not None
                    or prior.cancellation_receipt is not None
                    or prior.expiry_witness is not None
                ):
                    raise IntentStoreError("intent_abandon_unsent_required")
                current = replace(
                    prior,
                    revision=seq,
                    updated_at=at,
                    state=transition_order(prior.state, OrderEvent(OrderEventKind.REJECT)),
                    abandoned_before_submission=True,
                )
            elif prior is not None and value["kind"] in ("event", "submission_claim"):
                event = _read_event(data)
                if value["kind"] == "submission_claim":
                    if prior.cash_admission is None or event.kind is not OrderEventKind.SUBMIT:
                        raise IntentStoreError("intent_submission_reservation_required")
                    row = connection.execute(
                        "SELECT payload FROM account_snapshots WHERE revision=?",
                        (prior.cash_admission.account_revision,),
                    ).fetchone()
                    if row is None or not timedelta(0) <= at - _decode(
                        bytes(row[0])
                    ).captured_at <= timedelta(seconds=5):
                        raise IntentStoreError("intent_submission_account_stale")
                if event.kind is OrderEventKind.SUBMIT:
                    if any(
                        item.state.order_id != prior.state.order_id
                        and item.state.status
                        in (
                            OrderStatus.SUBMITTED,
                            OrderStatus.CANCEL_REQUESTED,
                            OrderStatus.UNKNOWN,
                            OrderStatus.RECONCILIATION_REQUIRED,
                        )
                        for item in states.values()
                    ):
                        raise IntentStoreError("intent_unresolved_order_blocks_submission")
                    build_place_order_request(prior.command, now=at)
                current = replace(
                    prior,
                    revision=seq,
                    updated_at=at,
                    state=transition_order(prior.state, event),
                )
            elif prior is not None and value["kind"] == "placement_receipt":
                if (
                    set(data) != {"response", "request_sha256"}
                    or prior.state.status not in (OrderStatus.SUBMITTED, OrderStatus.UNKNOWN)
                    or (
                        prior.state.status is OrderStatus.UNKNOWN
                        and prior.state.uncertain_from is not OrderStatus.SUBMITTED
                    )
                ):
                    raise IntentStoreError("intent_placement_receipt_state_conflict")
                receipt = parse_placement_receipt(
                    exact_json(data["response"]).encode(),
                    prior.command,
                    prepared_at=prior.prepared_at,
                    request_sha256=data["request_sha256"],
                    received_at=at,
                )
                venue_id = Identifier(str(receipt.order_id))
                if prior.state.venue_order_id not in (None, venue_id):
                    raise IntentStoreError("intent_placement_identity_conflict")
                if prior.placement_receipt is not None and (
                    prior.placement_receipt.request_sha256 != receipt.request_sha256
                    or prior.placement_receipt.response_sha256 != receipt.response_sha256
                ):
                    raise IntentStoreError("intent_placement_replay_conflict")
                state = prior.state
                if state.status is OrderStatus.SUBMITTED:
                    state = transition_order(state, OrderEvent(OrderEventKind.SUBMIT_TIMEOUT))
                current = replace(
                    prior,
                    revision=seq,
                    updated_at=at,
                    state=replace(
                        state,
                        venue_order_id=venue_id,
                        accepted_quantity=Quantity(receipt.admitted_quantity),
                    ),
                    placement_receipt=receipt,
                )
            elif prior is not None and value["kind"] == "cancellation_receipt":
                if (
                    set(data) != {"orderId", "tournamentId"}
                    or prior.state.venue_order_id is None
                    or prior.command.tournament_id is None
                    or prior.state.status not in (OrderStatus.CANCEL_REQUESTED, OrderStatus.UNKNOWN)
                    or (
                        prior.state.status is OrderStatus.UNKNOWN
                        and prior.state.uncertain_from is not OrderStatus.CANCEL_REQUESTED
                    )
                ):
                    raise IntentStoreError("intent_cancellation_receipt_state_conflict")
                receipt_cancel = parse_cancellation_receipt(
                    exact_json(dict(data, message="")).encode(),
                    order_id=int(prior.state.venue_order_id.value),
                    tournament_id=prior.command.tournament_id.value,
                    received_at=at,
                )
                state = prior.state
                if state.status is OrderStatus.CANCEL_REQUESTED:
                    state = transition_order(state, OrderEvent(OrderEventKind.CANCEL_TIMEOUT))
                current = replace(
                    prior,
                    revision=seq,
                    updated_at=at,
                    state=state,
                    cancellation_receipt=receipt_cancel,
                )
            elif prior is not None and value["kind"] == "expiry_witness":
                if (
                    set(data) != {"order", "projection_sequence", "checked_at"}
                    or prior.state.venue_order_id is None
                    or prior.command.tournament_id is None
                    or prior.state.status
                    not in (OrderStatus.UNKNOWN, OrderStatus.RECONCILIATION_REQUIRED)
                    or type(data["projection_sequence"]) is not int
                    or not 0 <= data["projection_sequence"] < 2**63
                ):
                    raise IntentStoreError("intent_expiry_witness_invalid")
                expiry_order = parse_order_detail(
                    exact_json(data["order"]).encode(),
                    order_id=int(prior.state.venue_order_id.value),
                    tournament_id=prior.command.tournament_id.value,
                )
                checked = utc(datetime.fromisoformat(data["checked_at"]))
                if (
                    expiry_order.expires_at is None
                    or expiry_order.expires_at > checked
                    or not timedelta(0) <= at - checked <= timedelta(seconds=5)
                ):
                    raise IntentStoreError("intent_expiry_witness_stale")
                current = replace(
                    prior,
                    revision=seq,
                    updated_at=at,
                    expiry_witness=ExpiryWitness(
                        expiry_order, data["projection_sequence"], checked
                    ),
                )
            elif prior is not None and value["kind"] == "recover" and prior.state.venue_order_id:
                witness = _read_witness(data, prior.command, prior.state.venue_order_id)
                snapshot = recovery_snapshot(prior, witness, at=at)
                if snapshot is None:
                    raise IntentStoreError("intent_recovery_incomplete")
                current = replace(
                    prior, revision=seq, updated_at=at, state=reconcile_order(prior.state, snapshot)
                )
            else:
                raise IntentStoreError("intent_journal_transition_invalid")
            states[local_id.value] = current
            sources[source] = payload, current
            previous, revision = digest, seq
        return states, sources, previous, revision

    def latest(self, local_id: Identifier) -> DurableIntent | None:
        if not isinstance(local_id, Identifier):
            raise IntentStoreError("intent_identity_invalid")
        try:
            with closing(self._connect()) as connection:
                return self._replay(connection)[0].get(local_id.value)
        except IntentStoreError:
            raise
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            InvalidOperation,
            StateStoreError,
        ):
            raise IntentStoreError("intent_store_recovery_failed") from None

    def all(self) -> tuple[DurableIntent, ...]:
        """Return one verified, immutable journal view for portfolio reconciliation."""
        try:
            with closing(self._connect()) as connection:
                states = self._replay(connection)[0]
                return tuple(states[key] for key in sorted(states))
        except IntentStoreError:
            raise
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            InvalidOperation,
            StateStoreError,
        ):
            raise IntentStoreError("intent_store_recovery_failed") from None

    def _append(
        self,
        local_id: Identifier,
        source: Identifier,
        *,
        at: datetime,
        expected: int,
        kind: str,
        data: dict[str, Any],
    ) -> DurableIntent:
        if not isinstance(local_id, Identifier) or not isinstance(source, Identifier):
            raise IntentStoreError("intent_identity_invalid")
        value = {
            "source": source.value,
            "local_id": local_id.value,
            "at": utc(at).isoformat(),
            "expected": expected,
            "kind": kind,
            "data": data,
        }
        payload = exact_json(value).encode()
        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                states, sources, previous, revision = self._replay(connection)
                if source.value in sources:
                    raw, current = sources[source.value]
                    if raw != payload:
                        raise IntentStoreError("intent_source_conflict")
                    connection.execute("COMMIT")
                    return current
                prior = states.get(local_id.value)
                if type(expected) is not int or expected != (prior.revision if prior else 0):
                    raise IntentStoreError("intent_revision_conflict")
                if kind == "register_cash":
                    SQLiteStateStore._economic_history(connection)
                    latest_account = connection.execute(
                        "SELECT MAX(revision) FROM account_snapshots"
                    ).fetchone()[0]
                    if latest_account != data["cash"]["account_revision"]:
                        raise IntentStoreError("intent_cash_account_revision_changed")
                if kind == "submission_claim":
                    if prior is None or prior.cash_admission is None:
                        raise IntentStoreError("intent_submission_reservation_required")
                    latest_account = connection.execute(
                        "SELECT MAX(revision) FROM account_snapshots"
                    ).fetchone()[0]
                    if latest_account != prior.cash_admission.account_revision:
                        raise IntentStoreError("intent_submission_account_revision_changed")
                connection.execute(
                    "INSERT INTO order_intent_events VALUES (?,?,?,?)",
                    (revision + 1, previous, _digest(revision + 1, previous, payload), payload),
                )
                result = self._replay(connection)[0][local_id.value]
                connection.execute("COMMIT")
                return result
        except IntentStoreError:
            raise
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            InvalidOperation,
            KeyError,
            TypeError,
            AttributeError,
            StateStoreError,
        ):
            raise IntentStoreError("intent_store_write_failed") from None

    def register(
        self,
        local_id: Identifier,
        command: PlaceOrderCommand,
        provenance: IntentProvenance,
        *,
        at: datetime,
    ) -> DurableIntent:
        if not isinstance(command, PlaceOrderCommand) or not isinstance(
            provenance, IntentProvenance
        ):
            raise IntentStoreError("intent_registration_invalid")
        prior = self.latest(local_id)
        if prior:
            if prior.command != command or prior.provenance != provenance:
                raise IntentStoreError("intent_command_conflict")
            return prior
        return self._append(
            local_id,
            local_id,
            at=at,
            expected=0,
            kind="register",
            data={"command": _command(command), "provenance": _provenance(provenance)},
        )

    def reserve(
        self,
        local_id: Identifier,
        command: PlaceOrderCommand,
        provenance: IntentProvenance,
        account: StoredSnapshot,
        limits: CashAdmissionLimits,
        *,
        fee_reserve: Decimal,
        at: datetime,
    ) -> DurableIntent:
        """Atomically admit and register against linked evidence in this same database.

        This bounded cash admission is additional evidence, not strategy/mapping,
        portfolio-risk or live-stage authorization. The ordinary register method
        remains diagnostic caller-asserted provenance and has no cash admission.
        """
        if (
            not isinstance(account, StoredSnapshot)
            or not isinstance(limits, CashAdmissionLimits)
            or not isinstance(fee_reserve, Decimal)
            or not isinstance(command, PlaceOrderCommand)
            or not isinstance(provenance, IntentProvenance)
        ):
            raise IntentStoreError("intent_cash_registration_invalid")
        prior = self.latest(local_id)
        if prior is not None:
            if (
                prior.command != command
                or prior.provenance != provenance
                or prior.cash_admission is None
                or prior.cash_admission.limits != limits
                or prior.cash_admission.fee_reserve != fee_reserve
            ):
                raise IntentStoreError("intent_cash_command_conflict")
            return prior
        return self._append(
            local_id,
            local_id,
            at=at,
            expected=0,
            kind="register_cash",
            data={
                "command": _command(command),
                "provenance": _provenance(provenance),
                "cash": {
                    "account_revision": account.revision,
                    "account_sha256": hashlib.sha256(_payload(account.snapshot)).hexdigest(),
                    "limits": {
                        "order": str(limits.maximum_order_notional),
                        "gross": str(limits.maximum_gross_exposure),
                        "minimum": str(limits.minimum_cash),
                        **({"sales": "true"} if limits.allow_sales else {}),
                        **(
                            {"outstanding": str(limits.maximum_outstanding_orders)}
                            if limits.maximum_outstanding_orders is not None
                            else {}
                        ),
                    },
                    "fee_reserve": str(fee_reserve),
                },
            },
        )

    def event(
        self,
        local_id: Identifier,
        source: Identifier,
        event: OrderEvent,
        *,
        at: datetime,
        expected_revision: int,
    ) -> DurableIntent:
        return self._append(
            local_id, source, at=at, expected=expected_revision, kind="event", data=_event(event)
        )

    def claim_submission(
        self, local_id: Identifier, *, at: datetime, expected_revision: int
    ) -> DurableIntent:
        """Commit a unique send attempt before I/O; a competing claim must fail.

        Unlike idempotent event ingestion, every caller gets a distinct source.
        Account revision and age are checked under the same database write lock.
        This proves reservation ownership, not strategy or live authorization.
        """
        return self._append(
            local_id,
            Identifier("submission-" + uuid.uuid4().hex),
            at=at,
            expected=expected_revision,
            kind="submission_claim",
            data=_event(OrderEvent(OrderEventKind.SUBMIT)),
        )

    def abandon_unsent(
        self, local_id: Identifier, *, at: datetime, expected_revision: int
    ) -> DurableIntent:
        """Close one never-claimed reservation under the same lock as submission.

        This is a local planning withdrawal, not a venue rejection. An ordinary
        REJECTED status cannot prove absence of a send. The dedicated replayed
        event can only follow RISK_APPROVED, and loses any race with a send claim.
        No stale account proof is needed to stop an order that was never sent.
        """
        return self._append(
            local_id,
            Identifier("abandon-" + uuid.uuid4().hex),
            at=at,
            expected=expected_revision,
            kind="abandon_unsent",
            data={},
        )

    def abandon_claimed_unsent(
        self, local_id: Identifier, *, at: datetime, expected_revision: int
    ) -> DurableIntent:
        """Withdraw the dispatcher's exact claim when HTTP was never entered.

        Only the running dispatcher can supply this program-flow evidence.
        It cannot resolve UNKNOWN after restart, a timeout or an HTTP response.
        CAS rejects a concurrent receipt/recovery and replay retains the claim.
        """
        return self._append(
            local_id,
            Identifier("abandon-before-http-" + uuid.uuid4().hex),
            at=at,
            expected=expected_revision,
            kind="abandon_claimed_unsent",
            data={"claim_revision": expected_revision},
        )

    def claim_cancellation(
        self, local_id: Identifier, *, at: datetime, expected_revision: int
    ) -> DurableIntent:
        """Commit a distinct cancellation claim; never give two callers one send."""
        return self.event(
            local_id,
            Identifier("cancel-send-" + uuid.uuid4().hex),
            OrderEvent(OrderEventKind.REQUEST_CANCEL),
            at=at,
            expected_revision=expected_revision,
        )

    def recover_inflight(
        self, local_id: Identifier, source: Identifier, *, at: datetime
    ) -> DurableIntent:
        prior = self.latest(local_id)
        if prior is None:
            raise IntentStoreError("intent_not_found")
        kinds = {
            OrderStatus.SUBMITTED: OrderEventKind.SUBMIT_TIMEOUT,
            OrderStatus.CANCEL_REQUESTED: OrderEventKind.CANCEL_TIMEOUT,
        }
        if prior.state.status not in kinds:
            return prior
        return self.event(
            local_id,
            source,
            OrderEvent(kinds[prior.state.status]),
            at=at,
            expected_revision=prior.revision,
        )

    def reconcile(
        self,
        local_id: Identifier,
        source: Identifier,
        witness: OrderReadWitness,
        *,
        at: datetime,
        expected_revision: int,
    ) -> DurableIntent:
        return self._append(
            local_id,
            source,
            at=at,
            expected=expected_revision,
            kind="recover",
            data=_witness(witness),
        )

    def placement_response(
        self,
        local_id: Identifier,
        source: Identifier,
        raw: bytes,
        *,
        request_sha256: str,
        at: datetime,
        expected_revision: int,
    ) -> DurableIntent:
        return self._append(
            local_id,
            source,
            at=at,
            expected=expected_revision,
            kind="placement_receipt",
            data={"response": _load(raw), "request_sha256": request_sha256},
        )

    def cancellation_response(
        self,
        local_id: Identifier,
        source: Identifier,
        raw: bytes,
        *,
        at: datetime,
        expected_revision: int,
    ) -> DurableIntent:
        prior = self.latest(local_id)
        if (
            prior is None
            or prior.state.venue_order_id is None
            or prior.command.tournament_id is None
        ):
            raise IntentStoreError("intent_cancellation_identity_required")
        receipt = parse_cancellation_receipt(
            raw,
            order_id=int(prior.state.venue_order_id.value),
            tournament_id=prior.command.tournament_id.value,
            received_at=at,
        )
        return self._append(
            local_id,
            source,
            at=at,
            expected=expected_revision,
            kind="cancellation_receipt",
            data={"orderId": receipt.order_id, "tournamentId": receipt.tournament_id},
        )

    def record_expiry(
        self,
        local_id: Identifier,
        source: Identifier,
        witness: ExpiryWitness,
        *,
        at: datetime,
        expected_revision: int,
    ) -> DurableIntent:
        normalized = _witness(
            OrderReadWitness(
                witness.order, (), Decimal(0), None, witness.projection_sequence, witness.checked_at
            )
        )
        return self._append(
            local_id,
            source,
            at=at,
            expected=expected_revision,
            kind="expiry_witness",
            data={
                "order": normalized["order"],
                "projection_sequence": witness.projection_sequence,
                "checked_at": utc(witness.checked_at).isoformat(),
            },
        )


def _digest(revision: int, previous: str, payload: bytes) -> str:
    return hashlib.sha256(
        str(revision).encode() + b"|" + previous.encode() + b"|" + payload
    ).hexdigest()
