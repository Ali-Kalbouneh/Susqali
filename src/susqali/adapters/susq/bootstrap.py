"""Bounded subscribe-before-snapshot replay without clearing delivery gaps."""

from dataclasses import dataclass, field, replace

from susqali.adapters.susq.stream import TournamentStreamState


@dataclass(slots=True)
class BootstrapWindow:
    revision: int | None
    packets: list[dict[str, object]] = field(default_factory=list, repr=False)
    size: int = 0
    overflow: bool = False

    def capture(self, payload: dict[str, object], *, wire_bytes: int) -> None:
        if self.overflow:
            return
        if len(self.packets) >= 64 or self.size + wire_bytes > 262_144:
            self.packets.clear()
            self.size = 0
            self.overflow = True
            return
        self.packets.append(payload)
        self.size += wire_bytes

    def replay(self, snapshot: TournamentStreamState) -> TournamentStreamState | None:
        """Replay only complete batches; uncertain/overflowed windows stay stale.

        REST supplies the authoritative full book. Delivery continuity starts at
        the revision observed before that request, rather than the last revision
        received while it waited. Book versions prevent older buffered books
        from replacing newer REST state. No packet can clear a gap/dirty latch.
        """
        if self.overflow or not self.packets:
            return None
        current = replace(snapshot, revision=self.revision, resync_required=False)
        covered: set[str] = set()
        for packet in self.packets:
            body = packet.get("payload")
            if packet.get("event") != "market_batch" or not isinstance(body, dict):
                return None
            if body.get("bookDirty"):
                return None
            current = current.accept_batch(body)
            if current.resync_required:
                return None
            books = body.get("books", [])
            assert isinstance(books, list)  # Validated by accept_batch.
            covered.update(str(book["exchangeId"]) for book in books)
        if self.revision is None and covered != {
            exchange.exchange_id.value for exchange in snapshot.detail.exchanges
        }:
            # An initial delivery cursor cannot prove what preceded its first
            # packet. Require full pushed books for every exchange in that case.
            return None
        return current
