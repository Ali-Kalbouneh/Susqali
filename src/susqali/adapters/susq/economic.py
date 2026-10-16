"""Private exact-number economic history witnesses, without trading authority."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from susqali.adapters.susq.account import _time
from susqali.adapters.susq.readonly import (
    SusqContractError,
    _decimal,
    _identifier,
    _load,
    _obj,
    _optional_decimal,
    _required_text,
)
from susqali.domain.values import Identifier


@dataclass(frozen=True, slots=True, repr=False)
class EconomicEntry:
    event_id: str
    kind: str
    at: datetime
    quantity: Decimal
    price: Decimal | None
    amount: Decimal | None
    transaction_type: str | None
    order_type: str | None
    outstanding_advance: Decimal | None
    exchange_id: Identifier | None = None
    market_id: Identifier | None = None
    component_id: str | None = None
    settlement_option: str | None = None
    cost_basis: Decimal | None = None
    settlement_type: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class EconomicPage:
    entries: tuple[EconomicEntry, ...]
    cursor: str | None


def _optional_label(value: object) -> str | None:
    if value is None:
        return None
    text = _required_text(value)
    if len(text) > 256:
        raise SusqContractError("economic_label_invalid")
    return text


def parse_economic(raw: bytes, tournament_id: str) -> EconomicPage:
    root = _obj(_load(raw))
    if set(root) != {"data", "pagination", "coverage"}:
        raise SusqContractError("economic_fields_invalid")
    coverage = _obj(root["coverage"])
    if set(coverage) != {"complete"} or coverage["complete"] is not True:
        raise SusqContractError("economic_history_incomplete")
    pagination = _obj(root["pagination"])
    cursor = pagination.get("nextCursor")
    if (
        set(pagination) != {"limit", "hasMore", "nextCursor"}
        or type(pagination["limit"]) is not int
        or not 1 <= pagination["limit"] <= 200
        or type(pagination["hasMore"]) is not bool
        or (cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048))
        or pagination["hasMore"] != (cursor is not None)
    ):
        raise SusqContractError("economic_pagination_invalid")
    rows = root["data"]
    if not isinstance(rows, list) or len(rows) > 200:
        raise SusqContractError("economic_entries_invalid")
    required = {
        "event_id",
        "event_type",
        "createdAt",
        "price",
        "quantity",
        "exchangeId",
        "marketId",
        "settlementOption",
        "currentPrice",
        "marketTitle",
        "marketImage",
        "orderType",
        "contractType",
        "description",
        "amount",
        "transactionType",
        "outstandingAdvanceAfter",
        "componentId",
        "reason",
        "tournamentId",
    }
    entries = []
    for value in rows:
        row = _obj(value)
        if (
            not required <= set(row) <= required | {"costBasis", "settlementType"}
            or row["tournamentId"] != tournament_id
            or row["event_type"] not in {"trade", "settlement", "deposit", "fee", "market_creation"}
            or row["orderType"] not in {None, "BUY", "SELL"}
        ):
            raise SusqContractError("economic_scope_or_schema_invalid")
        identifier = _required_text(row["event_id"])
        if len(identifier) > 256:
            raise SusqContractError("economic_id_invalid")
        transaction_type = row["transactionType"]
        if transaction_type is not None:
            transaction_type = _required_text(transaction_type)
        advance = row["outstandingAdvanceAfter"]
        entries.append(
            EconomicEntry(
                identifier,
                str(row["event_type"]),
                _time(row["createdAt"]),
                _decimal(row["quantity"]),
                _optional_decimal(row["price"], probability=True),
                _optional_decimal(row["amount"]),
                transaction_type,
                str(row["orderType"]) if row["orderType"] is not None else None,
                _decimal(advance, nonnegative=True) if advance is not None else None,
                _identifier(row["exchangeId"]) if row["exchangeId"] is not None else None,
                _identifier(row["marketId"]) if row["marketId"] is not None else None,
                _optional_label(row["componentId"]),
                _optional_label(row["settlementOption"]),
                _optional_decimal(row.get("costBasis"), nonnegative=True),
                _optional_label(row.get("settlementType")),
            )
        )
    if len({entry.event_id for entry in entries}) != len(entries):
        raise SusqContractError("economic_duplicate_id")
    return EconomicPage(tuple(entries), cursor)


def parse_collateral(raw: bytes, tournament_id: str) -> tuple[tuple[str, Decimal], ...]:
    root = _obj(_load(raw))
    if (
        set(root) not in ({"data"}, {"data", "availableAdvance"})
        or not isinstance(root["data"], list)
        or len(root["data"]) > 10000
    ):
        raise SusqContractError("collateral_fields_invalid")
    if "availableAdvance" in root:
        # Unused lending capacity is not cash or an outstanding advance.
        # Validate the current envelope without granting extra buying power.
        _decimal(root["availableAdvance"], nonnegative=True)
    components = []
    for value in root["data"]:
        row = _obj(value)
        if (
            set(row)
            != {
                "profileId",
                "tournamentId",
                "outstandingAdvance",
                "componentId",
                "coveredExchangeIds",
                "relationshipIds",
                "guaranteedPayoutFloor",
                "diagnostic",
            }
            or row["tournamentId"] != tournament_id
        ):
            raise SusqContractError("collateral_scope_invalid")
        if (
            not isinstance(row["profileId"], str)
            or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", row["profileId"])
            is None
        ):
            raise SusqContractError("collateral_profile_invalid")
        identifier = _required_text(row["componentId"])
        exchanges, relationships = row["coveredExchangeIds"], row["relationshipIds"]
        if (
            len(identifier) > 256
            or not isinstance(exchanges, list)
            or len(exchanges) > 10000
            or any(type(item) is not int or not 0 < item < 2**63 for item in exchanges)
            or len(set(exchanges)) != len(exchanges)
            or not isinstance(relationships, list)
            or len(relationships) > 10000
            or any(
                not isinstance(item, str)
                or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", item) is None
                for item in relationships
            )
            or (row["diagnostic"] is not None and not isinstance(row["diagnostic"], str))
        ):
            raise SusqContractError("collateral_schema_invalid")
        if row["guaranteedPayoutFloor"] is not None:
            _decimal(row["guaranteedPayoutFloor"], nonnegative=True)
        components.append((identifier, _decimal(row["outstandingAdvance"], nonnegative=True)))
    if len({key for key, _ in components}) != len(components):
        raise SusqContractError("collateral_duplicate_component")
    return tuple(sorted(components))
