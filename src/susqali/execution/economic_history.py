"""Canonical private financial rows and immutable-history checks, without authority."""

import json
from dataclasses import fields
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from susqali.adapters.susq.economic import EconomicEntry
from susqali.domain.values import Identifier, utc


class EconomicHistoryError(ValueError):
    """Fixed classifications only; financial records must never appear in errors."""


def history_payload(entries: tuple[EconomicEntry, ...], tournament_id: str) -> bytes:
    if (
        not isinstance(tournament_id, str)
        or str(UUID(tournament_id)) != tournament_id
        or type(entries) is not tuple
        or not 1 <= len(entries) <= 10000
        or any(not isinstance(item, EconomicEntry) for item in entries)
        or len({item.event_id for item in entries}) != len(entries)
    ):
        raise EconomicHistoryError("economic_history_invalid")
    rows = []
    for entry in sorted(entries, key=lambda item: item.event_id):
        row: dict[str, Any] = {}
        for field in fields(entry):
            value = getattr(entry, field.name)
            if isinstance(value, Identifier):
                value = value.value
            elif isinstance(value, datetime):
                value = utc(value).isoformat()
            elif isinstance(value, Decimal):
                if (
                    not value.is_finite()
                    or len(value.as_tuple().digits) > 36
                    or (value != 0 and not -18 <= value.adjusted() <= 18)
                ):
                    raise EconomicHistoryError("economic_history_number_invalid")
                value = format(value, "f")
                if "." in value:
                    value = value.rstrip("0").rstrip(".")
                if Decimal(value) == 0:
                    value = "0"
            elif value is not None and not isinstance(value, str):
                raise EconomicHistoryError("economic_history_field_invalid")
            if isinstance(value, str) and len(value) > 2048:
                raise EconomicHistoryError("economic_history_field_invalid")
            row[field.name] = value
        rows.append(row)
    payload = json.dumps(
        {"tournament_id": tournament_id, "entries": rows}, sort_keys=True, separators=(",", ":")
    ).encode()
    history_rows(payload)
    return payload


def history_rows(payload: bytes) -> tuple[str, dict[str, dict[str, Any]]]:
    value = json.loads(payload)
    if (
        not isinstance(value, dict)
        or set(value) != {"tournament_id", "entries"}
        or not isinstance(value["tournament_id"], str)
        or str(UUID(value["tournament_id"])) != value["tournament_id"]
        or not isinstance(value["entries"], list)
        or not 1 <= len(value["entries"]) <= 10000
        or json.dumps(value, sort_keys=True, separators=(",", ":")).encode() != payload
    ):
        raise EconomicHistoryError("economic_history_payload_invalid")
    rows: dict[str, dict[str, Any]] = {}
    expected = {field.name for field in fields(EconomicEntry)}
    for row in value["entries"]:
        if (
            not isinstance(row, dict)
            or set(row) != expected
            or not isinstance(row["event_id"], str)
            or not row["event_id"]
            or row["event_id"] in rows
        ):
            raise EconomicHistoryError("economic_history_payload_invalid")
        rows[row["event_id"]] = row
        if not isinstance(row["kind"], str) or not row["kind"] or not isinstance(row["at"], str):
            raise EconomicHistoryError("economic_history_payload_invalid")
        if utc(datetime.fromisoformat(row["at"])).isoformat() != row["at"]:
            raise EconomicHistoryError("economic_history_payload_invalid")
        numeric = {"quantity", "price", "amount", "outstanding_advance", "cost_basis"}
        for name, item in row.items():
            if name in numeric:
                if item is None and name != "quantity":
                    continue
                if not isinstance(item, str) or not 1 <= len(item) <= 100:
                    raise EconomicHistoryError("economic_history_payload_invalid")
                try:
                    amount = Decimal(item)
                except InvalidOperation:
                    raise EconomicHistoryError("economic_history_payload_invalid") from None
                if (
                    not amount.is_finite()
                    or len(amount.as_tuple().digits) > 36
                    or (amount != 0 and not -18 <= amount.adjusted() <= 18)
                ):
                    raise EconomicHistoryError("economic_history_number_invalid")
            elif item is not None and (not isinstance(item, str) or len(item) > 2048):
                raise EconomicHistoryError("economic_history_payload_invalid")
    if list(rows) != sorted(rows):
        raise EconomicHistoryError("economic_history_payload_invalid")
    return value["tournament_id"], rows


def require_extension(previous: bytes, current: bytes) -> None:
    old_scope, old_rows = history_rows(previous)
    scope, rows = history_rows(current)
    if old_scope != scope or any(rows.get(key) != row for key, row in old_rows.items()):
        raise EconomicHistoryError("economic_history_revised_or_missing")
