"""Subscription-wide cursor validation before routing books to market state."""

from dataclasses import replace

from susqali.adapters.kalshi.orderbook import KalshiBookError, KalshiOrderBook, _envelope
from susqali.domain.values import Identifier


class KalshiBookMultiplexer:
    """One subscription cursor, with independent full books for each ticker.

    Interleaved market messages advance the subscription cursor. A market's last
    update need not be the immediately preceding subscription message. Any fault
    clears all usable books; a new connection must construct a new multiplexer.
    """

    def __init__(self, tickers: tuple[Identifier, ...]) -> None:
        if (
            not isinstance(tickers, tuple)
            or not 1 <= len(tickers) <= 50
            or not all(isinstance(ticker, Identifier) for ticker in tickers)
            or len(set(tickers)) != len(tickers)
        ):
            raise KalshiBookError("Invalid multiplex subscription scope")
        self.tickers = frozenset(tickers)
        self.books: dict[Identifier, KalshiOrderBook] = {}
        self.subscription_id: int | None = None
        self.sequence: int | None = None
        self.failed = False

    def accept(self, raw: str | bytes, *, snapshot: bool) -> KalshiOrderBook:
        if self.failed:
            raise KalshiBookError("Multiplex subscription requires a new connection")
        try:
            kind = "orderbook_snapshot" if snapshot else "orderbook_delta"
            sid, sequence, _, body = _envelope(raw, kind)
            if (self.subscription_id is not None and sid != self.subscription_id) or (
                self.sequence is not None and sequence != self.sequence + 1
            ):
                raise KalshiBookError("Multiplex subscription cursor mismatch")
            ticker = body.get("market_ticker")
            if not isinstance(ticker, str):
                raise KalshiBookError("Multiplex market identity missing")
            identifier = Identifier(ticker)
            if identifier not in self.tickers:
                raise KalshiBookError("Multiplex market outside subscription")
            previous = self.books.get(identifier)
            if snapshot:
                book = KalshiOrderBook.from_snapshot(raw)
                if previous is not None and book.market_id != previous.market_id:
                    raise KalshiBookError("Multiplex market identity changed")
            else:
                if previous is None:
                    raise KalshiBookError("Multiplex delta before market snapshot")
                # The subscription cursor was checked above. Advance only the
                # parser's cursor, without altering depth or source timestamps.
                book = replace(previous, sequence=sequence - 1).apply_delta(raw)
            self.books[identifier] = book
            self.subscription_id, self.sequence = sid, sequence
            return book
        except ValueError:
            self.books.clear()
            self.failed = True
            raise KalshiBookError("Multiplex book requires resynchronization") from None
