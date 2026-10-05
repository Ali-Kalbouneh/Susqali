"""Private, bounded source evidence; authentication and account traffic are excluded."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from susqali.adapters.kalshi.orderbook import (
    KalshiOrderBook,
    _decimal,
    _envelope,
    _price,
    _timestamp,
)
from susqali.adapters.polymarket.book import _decimal as poly_decimal
from susqali.adapters.polymarket.book import _time as poly_time
from susqali.adapters.polymarket.book import parse_book
from susqali.adapters.streaming import message_object
from susqali.adapters.susq.readonly import (
    _book_levels,
    _book_version,
    parse_tournament_market_detail,
)
from susqali.domain.values import Identifier, MarketKey, utc
from susqali.simulation.recorded import _market
from susqali.storage.live import JournalError

LIMIT = 50_000_000


def exact_json(value: object) -> str:
    """Serialize decoded source numbers without converting Decimal to float."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise JournalError("source_number_invalid")
        return str(value)
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(json.dumps(k) + ":" + exact_json(v) for k, v in sorted(value.items()))
            + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(exact_json(v) for v in value) + "]"
    if value is None or isinstance(value, (str, bool)) or type(value) is int:
        return json.dumps(value)
    raise JournalError("source_value_invalid")


def sanitized_body(kind: str, raw: str | bytes) -> str:
    """Allow only market-data schemas; never accept generic messages or headers."""
    body = message_object(raw)
    if kind in {"kalshi_snapshot", "kalshi_delta"}:
        allowed = {"type", "sid", "seq", "sending_ts_ms", "msg"}
        if kind == "kalshi_snapshot":
            allowed.add("id")
        msg = body.get("msg")
        fields = {"market_ticker", "market_id"}
        fields |= (
            {"yes_dollars_fp", "no_dollars_fp"}
            if kind == "kalshi_snapshot"
            else {"price_dollars", "delta_fp", "side", "ts", "ts_ms"}
        )
        if not body.keys() <= allowed or not isinstance(msg, dict) or set(msg) != fields:
            raise JournalError("source_schema_invalid")
        if body.get("type") != kind.replace("kalshi_", "orderbook_"):
            raise JournalError("source_schema_invalid")
    elif kind in {"polymarket_book", "polymarket_rest"}:
        allowed = {
            "event_type",
            "market",
            "asset_id",
            "timestamp",
            "hash",
            "bids",
            "asks",
            "min_order_size",
            "tick_size",
            "neg_risk",
            "last_trade_price",
        }
        if not body.keys() <= allowed or (
            body.get("event_type") != "book" if kind == "polymarket_book" else "event_type" in body
        ):
            raise JournalError("source_schema_invalid")
        for side in ("bids", "asks"):
            levels = body.get(side)
            if not isinstance(levels, list) or any(
                not isinstance(level, dict) or set(level) != {"price", "size"} for level in levels
            ):
                raise JournalError("source_schema_invalid")
    elif kind == "polymarket_hint":
        event_type = body.get("event_type")
        common = {"event_type", "market", "timestamp"}
        if event_type == "price_change":
            if set(body) != common | {"price_changes"}:
                raise JournalError("source_schema_invalid")
            changes = body["price_changes"]
            if not isinstance(changes, list) or not 1 <= len(changes) <= 10000:
                raise JournalError("source_schema_invalid")
        elif event_type == "best_bid_ask":
            if (
                not common | {"asset_id"}
                <= set(body)
                <= common | {"asset_id", "best_bid", "best_ask", "spread"}
            ):
                raise JournalError("source_schema_invalid")
            changes = [{key: value for key, value in body.items() if key not in common}]
        else:
            raise JournalError("source_schema_invalid")
        poly_time(body["timestamp"])
        market = body["market"]
        if not isinstance(market, str) or len(market) != 66 or not market.startswith("0x"):
            raise JournalError("source_schema_invalid")
        try:
            int(market[2:], 16)
        except ValueError:
            raise JournalError("source_schema_invalid") from None
        for change in changes:
            if not isinstance(change, dict) or not {"asset_id"} <= set(change) <= {
                "asset_id",
                "price",
                "size",
                "side",
                "hash",
                "best_bid",
                "best_ask",
                "spread",
            }:
                raise JournalError("source_schema_invalid")
            token = change["asset_id"]
            if (
                not isinstance(token, str)
                or not token.isascii()
                or not token.isdigit()
                or len(token) > 100
            ):
                raise JournalError("source_schema_invalid")
            for key in ("price", "best_bid", "best_ask", "spread"):
                if key in change:
                    poly_decimal(change[key], probability=True)
            if "size" in change:
                poly_decimal(change["size"])
            if "side" in change and change["side"] not in {"BUY", "SELL"}:
                raise JournalError("source_schema_invalid")
            if "hash" in change and (
                not isinstance(change["hash"], str) or len(change["hash"]) > 256
            ):
                raise JournalError("source_schema_invalid")
    elif kind == "susq_batch":
        # Strip the transport envelope and all participant/order/trade identifiers.
        outer = body.get("payload")
        if (
            body.get("event") != "broadcast"
            or not isinstance(outer, dict)
            or outer.get("event") != "market_batch"
            or not isinstance(outer.get("payload"), dict)
        ):
            raise JournalError("source_schema_invalid")
        incoming = outer["payload"]
        body = {
            k: v
            for k, v in incoming.items()
            if k in {"delivery", "resyncRequired", "books", "trades", "bookDirty", "marketSettled"}
        }
        raw_delivery = body.get("delivery")
        if not isinstance(raw_delivery, dict):
            raise JournalError("source_schema_invalid")
        delivery = {
            key: value
            for key, value in raw_delivery.items()
            if key in {"revision", "previousRevision"}
        }
        body["delivery"] = delivery
        if (
            not isinstance(delivery, dict)
            or set(delivery) != {"revision", "previousRevision"}
            or any(type(v) is not int or v < 0 for v in delivery.values())
        ):
            raise JournalError("source_schema_invalid")
        if (
            delivery["previousRevision"] > delivery["revision"]
            or type(body.get("resyncRequired", False)) is not bool
        ):
            raise JournalError("source_schema_invalid")
        books = body.get("books", [])
        if not isinstance(books, list):
            raise JournalError("source_schema_invalid")
        for book in books:
            if not isinstance(book, dict) or set(book) != {
                "exchangeId",
                "asOf",
                "nextExpiryAt",
                "bids",
                "asks",
            }:
                raise JournalError("source_schema_invalid")
            if type(book["exchangeId"]) is not int or book["exchangeId"] < 0:
                raise JournalError("source_schema_invalid")
            expiry = book["nextExpiryAt"]
            if expiry is not None:
                if not isinstance(expiry, str):
                    raise JournalError("source_schema_invalid")
                utc(datetime.fromisoformat(expiry.replace("Z", "+00:00")))
            _book_version(book["asOf"])
            _book_levels(book["bids"])
            _book_levels(book["asks"])
            version = book["asOf"]
            if not isinstance(version, dict) or set(version) != {"sequence", "at"}:
                raise JournalError("source_schema_invalid")
            for side in ("bids", "asks"):
                levels = book[side]
                if not isinstance(levels, list) or any(
                    not isinstance(level, dict) or set(level) != {"price", "quantity"}
                    for level in levels
                ):
                    raise JournalError("source_schema_invalid")
        for field in ("trades", "bookDirty", "marketSettled"):
            if field not in body:
                continue
            rows = body[field]
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise JournalError("source_schema_invalid")
            for row in rows:
                for key in ("marketId", "tournamentId"):
                    if key in row and not isinstance(row[key], (str, int)):
                        raise JournalError("source_schema_invalid")
                sequence = row.get("sequence")
                if sequence is not None and (type(sequence) is not int or sequence < 0):
                    raise JournalError("source_schema_invalid")
            body[field] = [
                {k: v for k, v in row.items() if k in {"marketId", "tournamentId", "sequence"}}
                for row in rows
            ]
        # Keep a fixed public envelope so privacy validation is idempotent on restore.
        body = {"event": "broadcast", "payload": {"event": "market_batch", "payload": body}}
    elif kind == "susq_connection":
        if (
            set(body) != {"state"}
            or not isinstance(body["state"], str)
            or body["state"] not in {"connected", "disconnected"}
        ):
            raise JournalError("source_schema_invalid")
    elif kind == "susq_control":
        outer = body.get("payload")
        if (
            body.get("event") != "broadcast"
            or not isinstance(outer, dict)
            or outer.get("event") not in {"book_dirty", "market_settled"}
            or not isinstance(outer.get("payload"), dict)
        ):
            raise JournalError("source_schema_invalid")
        # Retain the invalidation event, excluding participant/settlement IDs.
        body = {"event": "broadcast", "payload": {"event": outer["event"], "payload": {}}}
    elif kind == "susq_rest":
        allowed = {
            "id",
            "title",
            "status",
            "createdAt",
            "settlementDate",
            "settledWith",
            "settledOn",
            "categories",
            "isComposite",
            "isMultiOutcome",
            "exchanges",
            "creator",
            "overround",
            "hasArbitrageOpportunity",
            "thumbnailUrl",
        }
        if not body.keys() <= allowed:
            raise JournalError("source_schema_invalid")
        # Creator and settlement-user metadata are never part of book normalization.
        body["creator"] = None
        body["settledWith"] = None
        body.pop("thumbnailUrl", None)
        exchanges = body.get("exchanges")
        if not isinstance(exchanges, list):
            raise JournalError("source_schema_invalid")
        for exchange in exchanges:
            if not isinstance(exchange, dict) or not exchange.keys() <= {
                "id",
                "option",
                "latestPrice",
                "initialPrice",
                "bids",
                "asks",
                "bestBid",
                "bestAsk",
                "asOf",
            }:
                raise JournalError("source_schema_invalid")
            for side in ("bids", "asks"):
                levels = exchange.get(side)
                if not isinstance(levels, list) or any(
                    not isinstance(level, dict) or set(level) != {"price", "quantity"}
                    for level in levels
                ):
                    raise JournalError("source_schema_invalid")
            version = exchange.get("asOf")
            if version is not None and (
                not isinstance(version, dict) or set(version) != {"sequence", "at"}
            ):
                raise JournalError("source_schema_invalid")
    else:
        raise JournalError("source_kind_forbidden")
    cleaned = exact_json(body)
    try:
        if kind == "kalshi_snapshot":
            KalshiOrderBook.from_snapshot(cleaned)
        elif kind == "kalshi_delta":
            _, _, _, msg = _envelope(cleaned, "orderbook_delta")
            _price(msg["price_dollars"])
            _decimal(msg["delta_fp"], signed=True)
            _timestamp(msg["ts"], msg["ts_ms"])
            if (
                msg["side"] not in {"yes", "no"}
                or not isinstance(msg["market_ticker"], str)
                or not isinstance(msg["market_id"], str)
            ):
                raise JournalError("source_schema_invalid")
        elif kind in {"polymarket_book", "polymarket_rest"}:
            token = body.get("asset_id")
            if not isinstance(token, str):
                raise JournalError("source_schema_invalid")
            parse_book(cleaned, expected_token_id=Identifier(token))
        elif kind == "susq_rest":
            parse_tournament_market_detail(cleaned)
    except (ValueError, TypeError, KeyError):
        raise JournalError("source_schema_invalid") from None
    return cleaned


class SourceJournal:
    """Atomic hash-chained source bodies with exact numbers and private file modes."""

    def __init__(self, path: Path) -> None:
        if path.is_symlink():
            raise JournalError("source_path_invalid")
        self.path = path
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with closing(self.connect()) as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS source (revision INTEGER PRIMARY KEY, "
                    "payload BLOB NOT NULL, prior TEXT NOT NULL, digest TEXT NOT NULL)"
                )
            path.chmod(0o600)
            self.verify()
        except (OSError, sqlite3.Error):
            raise JournalError("source_unavailable") from None

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def append(
        self, kind: str, raw: str | bytes, at: datetime, market: MarketKey, connection: int
    ) -> None:
        if type(connection) is not int or connection < 1:
            raise JournalError("source_connection_invalid")
        try:
            cleaned = sanitized_body(kind, raw)
        except (ValueError, TypeError):
            raise JournalError("source_schema_invalid") from None
        payload = exact_json(
            {
                "schema_version": 1,
                "kind": kind,
                "body": cleaned,
                "received_at": utc(at).isoformat(),
                "market_key": market.stable_key(),
                "connection": connection,
            }
        ).encode()
        self._append_payload(payload)

    def append_scoped(
        self, kind: str, raw: str | bytes, at: datetime, market_id: str, connection: int
    ) -> None:
        """Record Susquehanna identities even when no canonical election key exists."""
        if (
            kind not in {"susq_rest", "susq_batch", "susq_control", "susq_connection"}
            or not isinstance(market_id, str)
            or re.fullmatch(r"[0-9]{1,20}", market_id) is None
            or type(connection) is not int
            or connection < 1
        ):
            raise JournalError("source_scope_invalid")
        cleaned = sanitized_body(kind, raw)
        if kind == "susq_rest" and str(message_object(cleaned).get("id")) != market_id:
            raise JournalError("source_scope_invalid")
        self._append_payload(
            exact_json(
                {
                    "schema_version": 2,
                    "kind": kind,
                    "body": cleaned,
                    "received_at": utc(at).isoformat(),
                    "venue_market_id": market_id,
                    "connection": connection,
                }
            ).encode()
        )

    def _append_payload(self, payload: bytes) -> None:
        if len(payload) > 1_000_000:
            raise JournalError("source_record_oversized")
        try:
            with closing(self.connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT revision,digest FROM source ORDER BY revision DESC LIMIT 1"
                ).fetchone()
                revision, prior = (row[0] + 1, row[1]) if row else (1, "0" * 64)
                size = (
                    db.execute("PRAGMA page_count").fetchone()[0]
                    * db.execute("PRAGMA page_size").fetchone()[0]
                )
                if size + len(payload) > LIMIT:
                    raise JournalError("source_size_limit")
                digest = hashlib.sha256(prior.encode() + payload).hexdigest()
                db.execute(
                    "INSERT INTO source VALUES (?,?,?,?)", (revision, payload, prior, digest)
                )
                db.execute("COMMIT")
        except (OSError, sqlite3.Error):
            raise JournalError("source_write_failed") from None

    def records(self) -> tuple[dict[str, object], ...]:
        try:
            with closing(self.connect()) as db:
                if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise JournalError("source_integrity_failure")
                records: list[dict[str, object]] = []
                prior = "0" * 64
                size = 0
                for revision, payload, previous, digest in db.execute(
                    "SELECT revision,payload,prior,digest FROM source ORDER BY revision"
                ):
                    size += len(payload)
                    if (
                        revision != len(records) + 1
                        or previous != prior
                        or size > LIMIT
                        or hashlib.sha256(prior.encode() + payload).hexdigest() != digest
                    ):
                        raise JournalError("source_chain_invalid")
                    item = message_object(payload)
                    version = item.get("schema_version")
                    identity_field = "venue_market_id" if version == 2 else "market_key"
                    if (
                        set(item)
                        != {
                            "schema_version",
                            "kind",
                            "body",
                            "received_at",
                            identity_field,
                            "connection",
                        }
                        or type(item["schema_version"]) is not int
                        or item["schema_version"] not in (1, 2)
                    ):
                        raise JournalError("source_record_invalid")
                    if not isinstance(item["kind"], str) or not isinstance(item["body"], str):
                        raise JournalError("source_record_invalid")
                    if sanitized_body(item["kind"], item["body"]) != item["body"]:
                        raise JournalError("source_privacy_conflict")
                    if type(item["connection"]) is not int or item["connection"] < 1:
                        raise JournalError("source_record_invalid")
                    if not isinstance(item["received_at"], str):
                        raise JournalError("source_record_invalid")
                    utc(datetime.fromisoformat(item["received_at"]))
                    if version == 1:
                        _market(item["market_key"])
                    elif (
                        item["kind"]
                        not in {"susq_rest", "susq_batch", "susq_control", "susq_connection"}
                        or not isinstance(item["venue_market_id"], str)
                        or re.fullmatch(r"[0-9]{1,20}", item["venue_market_id"]) is None
                        or (
                            item["kind"] == "susq_rest"
                            and str(message_object(item["body"]).get("id"))
                            != item["venue_market_id"]
                        )
                    ):
                        raise JournalError("source_scope_invalid")
                    if exact_json(item).encode() != payload:
                        raise JournalError("source_encoding_invalid")
                    records.append(item)
                    prior = digest
                return tuple(records)
        except (OSError, sqlite3.Error, ValueError):
            raise JournalError("source_read_failed") from None

    def verify(self) -> tuple[int, str]:
        records = self.records()
        prior = "0" * 64
        for item in records:
            prior = hashlib.sha256(prior.encode() + exact_json(item).encode()).hexdigest()
        return len(records), prior

    def backup(self, destination: Path) -> str:
        if (
            destination.exists()
            or destination.is_symlink()
            or destination.resolve() == self.path.resolve()
        ):
            raise JournalError("source_backup_destination_exists")
        expected = self.verify()
        try:
            descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
            with closing(self.connect()) as source, closing(sqlite3.connect(destination)) as target:
                source.backup(target)
            if SourceJournal(destination).verify() != expected:
                raise JournalError("source_backup_conflict")
            return hashlib.sha256(destination.read_bytes()).hexdigest()
        except (OSError, sqlite3.Error):
            raise JournalError("source_backup_failed") from None
