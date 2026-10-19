"""Versioned exact decision snapshots; no network, account writes or live authority."""

import json
import re
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from types import UnionType
from typing import Any, get_args, get_origin, get_type_hints

from susqali.domain.values import FractionalFillQuantity, Quantity
from susqali.finance.decision import (
    FinancialDecision,
    FinancialDecisionRequest,
    evaluate_financial_decision,
)

MAXIMUM_RECORD_BYTES = 2_000_000


class DecisionRecordingError(ValueError):
    pass


@dataclass(frozen=True, slots=True, repr=False)
class RuntimeEvaluation:
    inputs: FinancialDecisionRequest
    decision: FinancialDecision
    account_revision: int
    configuration_hash: str
    mapping_hash: str
    model_hash: str


def _json(value: object, depth: int = 0) -> object:
    if depth > 32:
        raise DecisionRecordingError("decision_record_depth_exceeded")
    if isinstance(value, Enum):
        return value.value
    if value is None or type(value) in (str, bool, int):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise DecisionRecordingError("decision_record_amount_invalid")
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (tuple, frozenset)):
        items = [_json(item, depth + 1) for item in value]
        return sorted(items, key=_canonical) if isinstance(value, frozenset) else items
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _json(getattr(value, item.name), depth + 1) for item in fields(value)}
    raise DecisionRecordingError("decision_record_type_invalid")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _typed(value: object, expected: Any, depth: int = 0) -> Any:
    """Construct only types reachable from the trusted request's annotations.

    The payload never supplies a module, type name, import or callable. Strict
    field sets make schema changes explicit, rather than filling new defaults.
    """
    if depth > 32:
        raise DecisionRecordingError("decision_record_depth_exceeded")
    origin, args = get_origin(expected), get_args(expected)
    if origin is UnionType:
        if value is None and type(None) in args:
            return None
        candidates = [item for item in args if item is not type(None)]
        if set(candidates) == {Quantity, FractionalFillQuantity}:
            if type(value) is not dict or set(value) != {"units"}:
                raise DecisionRecordingError("decision_record_quantity_invalid")
            kind = Quantity if type(value["units"]) is int else FractionalFillQuantity
            return _typed(value, kind, depth + 1)
        if len(candidates) != 1:
            raise DecisionRecordingError("decision_record_union_unsupported")
        return _typed(value, candidates[0], depth + 1)
    if origin in (tuple, frozenset):
        if type(value) is not list:
            raise DecisionRecordingError("decision_record_collection_invalid")
        if origin is frozenset or (len(args) == 2 and args[1] is Ellipsis):
            items = tuple(_typed(item, args[0], depth + 1) for item in value)
        else:
            if len(value) != len(args):
                raise DecisionRecordingError("decision_record_collection_invalid")
            items = tuple(
                _typed(item, kind, depth + 1) for item, kind in zip(value, args, strict=True)
            )
        if origin is frozenset:
            result = frozenset(items)
            if len(result) != len(items):
                raise DecisionRecordingError("decision_record_duplicate_set_member")
            return result
        return items
    if expected in (str, bool, int):
        if type(value) is not expected:
            raise DecisionRecordingError("decision_record_scalar_invalid")
        return value
    if expected in (Decimal, datetime, date):
        if type(value) is not str:
            raise DecisionRecordingError("decision_record_scalar_invalid")
        if expected is Decimal:
            amount = Decimal(value)
            if not amount.is_finite() or len(value) > 256:
                raise DecisionRecordingError("decision_record_amount_invalid")
            return amount
        return expected.fromisoformat(value)
    if isinstance(expected, type) and issubclass(expected, Enum):
        if type(value) is not str:
            raise DecisionRecordingError("decision_record_enum_invalid")
        return expected(value)
    if isinstance(expected, type) and is_dataclass(expected):
        names = {item.name for item in fields(expected)}
        if type(value) is not dict or set(value) != names:
            raise DecisionRecordingError("decision_record_fields_invalid")
        hints = get_type_hints(expected)
        return expected(**{name: _typed(value[name], hints[name], depth + 1) for name in names})
    raise DecisionRecordingError("decision_record_type_invalid")


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise DecisionRecordingError("decision_record_duplicate_field")
        result[name] = value
    return result


def _reject_number(value: str) -> None:
    raise DecisionRecordingError("decision_record_number_invalid")


def _metadata(value: dict[str, object], code_revision: str) -> None:
    if (
        not isinstance(code_revision, str)
        or re.fullmatch("[a-f0-9]{40}", code_revision) is None
        or value["code_revision"] != code_revision
        or type(value["account_revision"]) is not int
        or value["account_revision"] < 1
        or type(value["schema_version"]) is not int
        or value["schema_version"] not in (1, 2)
    ):
        raise DecisionRecordingError("decision_record_version_invalid")
    for name in ("configuration_hash", "mapping_hash", "model_hash"):
        digest = value[name]
        if not isinstance(digest, str) or re.fullmatch("[a-f0-9]{64}", digest) is None:
            raise DecisionRecordingError("decision_record_provenance_invalid")


def encode_evaluation(record: RuntimeEvaluation, *, code_revision: str) -> bytes:
    """Validate typed inputs and the full decision before persisting private data."""
    try:
        if type(record) is not RuntimeEvaluation:
            raise DecisionRecordingError("decision_record_type_invalid")
        payload = _canonical(
            {"schema_version": 2, "code_revision": code_revision, **_record_fields(record)}
        ).encode()
        restored = decode_evaluation(payload, code_revision=code_revision)
        if restored != record:
            raise DecisionRecordingError("decision_record_roundtrip_changed")
        return payload
    except (TypeError, ValueError, ArithmeticError, AttributeError, RecursionError):
        raise DecisionRecordingError("decision_record_invalid") from None


def _record_fields(record: RuntimeEvaluation) -> dict[str, object]:
    return {item.name: _json(getattr(record, item.name)) for item in fields(record)}


def decode_evaluation(payload: bytes, *, code_revision: str) -> RuntimeEvaluation:
    """Replay with the pinned engine revision; a differing result fails closed."""
    try:
        if type(payload) is not bytes or len(payload) > MAXIMUM_RECORD_BYTES:
            raise DecisionRecordingError("decision_record_size_invalid")
        value = json.loads(
            payload,
            object_pairs_hook=_unique,
            parse_float=_reject_number,
            parse_constant=_reject_number,
        )
        names = {item.name for item in fields(RuntimeEvaluation)} | {
            "schema_version",
            "code_revision",
        }
        if type(value) is not dict or set(value) != names:
            raise DecisionRecordingError("decision_record_fields_invalid")
        _metadata(value, code_revision)
        legacy = value["schema_version"] == 1
        raw_inputs = value["inputs"]
        if legacy:
            if type(raw_inputs) is not dict or "allow_position_exits" in raw_inputs:
                raise DecisionRecordingError("decision_record_fields_invalid")
            raw_inputs = dict(raw_inputs, allow_position_exits=False)
        inputs = _typed(raw_inputs, FinancialDecisionRequest)
        decision = evaluate_financial_decision(inputs)
        projected_decision = _json(decision)
        assert isinstance(projected_decision, dict)
        if legacy and projected_decision["intent"] is not None:
            legacy_intent = projected_decision["intent"]
            assert isinstance(legacy_intent, dict)
            legacy_intent.pop("action")
        if projected_decision != value["decision"]:
            raise DecisionRecordingError("decision_record_replay_mismatch")
        restored = RuntimeEvaluation(
            inputs,
            decision,
            value["account_revision"],
            value["configuration_hash"],
            value["mapping_hash"],
            value["model_hash"],
        )
        projected = _record_fields(restored)
        if legacy:
            legacy_inputs = projected["inputs"]
            assert isinstance(legacy_inputs, dict)
            legacy_inputs.pop("allow_position_exits")
            projected["decision"] = projected_decision
        if (
            payload
            != _canonical(
                {
                    "schema_version": value["schema_version"],
                    "code_revision": code_revision,
                    **projected,
                }
            ).encode()
        ):
            raise DecisionRecordingError("decision_record_encoding_noncanonical")
        return restored
    except (TypeError, ValueError, KeyError, ArithmeticError, AttributeError, RecursionError):
        raise DecisionRecordingError("decision_record_invalid") from None
