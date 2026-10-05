"""Isolate topic revisions and REST recovery for a complete competition catalog."""

import re
from dataclasses import replace

from susqali.adapters.streaming import StreamError
from susqali.adapters.susq.catalog import TournamentCatalog
from susqali.adapters.susq.readonly import TournamentMarketDetail
from susqali.adapters.susq.stream import TournamentStreamState


class TournamentMultiplexer:
    """A single writer; no credentials, strategy decisions, or order authority.

    Subscribe before initializing each market over REST. Batches arriving before
    its first snapshot are invalidation hints; they cannot create a usable book.
    A later batch cannot clear a gap. Only a valid REST recovery can do that.
    """

    def __init__(self, catalog: TournamentCatalog, tournament_id: str) -> None:
        if (
            not isinstance(tournament_id, str)
            or re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", tournament_id) is None
            or not 1 <= len(catalog.markets) <= 10000
            or len({m.market_id for m in catalog.markets}) != len(catalog.markets)
            or any(re.fullmatch(r"[0-9]{1,20}", m.market_id.value) is None for m in catalog.markets)
        ):
            raise StreamError("competition_stream_scope_invalid")
        self.tournament_id = tournament_id
        self.markets = {m.market_id.value: m for m in catalog.markets}
        self.states: dict[str, TournamentStreamState] = {}
        self._topics = {
            f"realtime:tournament:{tournament_id}:market:{identifier}": identifier
            for identifier in self.markets
        }

    def snapshot(self, detail: TournamentMarketDetail) -> TournamentStreamState:
        identifier = detail.market_id.value
        expected = self.markets.get(identifier)
        if (
            expected is None
            or detail.title != expected.title
            or detail.status != expected.status
            or {e.exchange_id: e.option for e in detail.exchanges}
            != {e.exchange_id: e.option for e in expected.exchanges}
        ):
            raise StreamError("competition_snapshot_identity_mismatch")
        previous = self.states.get(identifier)
        state = (
            previous.accept_rest(detail)
            if previous is not None
            else TournamentStreamState(detail, self.tournament_id)
        )
        self.states[identifier] = state
        return state

    def broadcast(self, topic: str, payload: dict[str, object]) -> TournamentStreamState | None:
        identifier = self._topics.get(topic)
        if identifier is None:
            raise StreamError("competition_topic_scope_mismatch")
        event = payload.get("event")
        if event not in ("market_batch", "book_dirty", "market_settled"):
            raise StreamError("competition_broadcast_invalid")
        body = payload.get("payload")
        if not isinstance(body, dict):
            raise StreamError("competition_broadcast_invalid")
        previous = self.states.get(identifier)
        if previous is None:
            return None
        state = (
            previous.accept_batch(body)
            if event == "market_batch"
            else replace(previous, resync_required=True)
        )
        self.states[identifier] = state
        return state

    def invalidate_all(self) -> None:
        """A new connection needs REST and starts new topic revision tracking."""
        self.states = {
            identifier: replace(state, revision=None, resync_required=True)
            for identifier, state in self.states.items()
        }

    def invalidate_connection(self, identifiers: tuple[str, ...]) -> None:
        """Reset revisions only for the disconnected shard before resubscribing."""
        if any(identifier not in self.markets for identifier in identifiers):
            raise StreamError("competition_market_scope_mismatch")
        for identifier in identifiers:
            if identifier in self.states:
                self.states[identifier] = replace(
                    self.states[identifier], revision=None, resync_required=True
                )

    def invalidate_market(self, identifier: str) -> None:
        if identifier not in self.markets:
            raise StreamError("competition_market_scope_mismatch")
        if identifier in self.states:
            self.states[identifier] = replace(self.states[identifier], resync_required=True)

    def shards(self, maximum_topics: int = 25) -> tuple[tuple[str, ...], ...]:
        """Bound channels per socket without multiplying credentials or polling."""
        if type(maximum_topics) is not int or not 1 <= maximum_topics <= 50:
            raise StreamError("competition_shard_size_invalid")
        # Catalog order is explicit and deterministic. Production can put its
        # selected execution markets first without dropping the remaining feed.
        ids = tuple(self.markets)
        return tuple(ids[i : i + maximum_topics] for i in range(0, len(ids), maximum_topics))
