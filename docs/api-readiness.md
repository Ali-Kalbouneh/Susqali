# Phase 1 API readiness (read-only research)

Reviewed 2026-09-29 against official documentation. This is an implementation
boundary note, not a claim that venue metadata or market rules have been
refreshed for any configured mapping. Do not enable a mapping based on this note.

## Kalshi

- The public `GET /trade-api/v2/events` endpoint documents nested markets and
  examples without authentication. Use it only for public discovery fixtures;
  paginate and validate response shape rather than treating a successful HTTP
  response as mapping approval.
- The WebSocket connection guide says an API key is required for the handshake,
  including channels whose data is public. Therefore a live Kalshi stream is
  intentionally out of the current offline-only scope. A key is needed only if
  the user later chooses authenticated read-only integration; never ask for it
  in chat or save it in the repo.
- The documented orderbook stream uses an initial snapshot and subsequent
  deltas with sequence information. Current message examples include outer
  `sending_ts_ms` as well as `sid` and `seq`; the parser requires these fields.
  The channel documentation supports `update_subscription` with `action:
  get_snapshot` for a recovery snapshot. The offline state model now marks a
  book unusable after a rejected delta, creates that request shape, blocks later
  deltas, and restores usability only after a valid replacement snapshot.
- The offline Kalshi adapter currently parses nested event discovery and the
  documented orderbook snapshot/delta message shapes. Its state fold is
  deliberately one-market-per-subscription and rejects any non-contiguous
  sequence. The docs show `seq` on messages but do not explicitly define its
  scope; validate that assumption against current protocol behavior before a
  live adapter relies on it. No transport/reconnect implementation exists yet.

Official references: [Get Events](https://docs.kalshi.com/api-reference/events/get-events),
[WebSocket connection](https://docs.kalshi.com/websockets/websocket-connection),
[Orderbook updates](https://docs.kalshi.com/websockets/orderbook-updates).

## Polymarket

- Public CLOB book snapshots are available through the public market-data
  interface without account authentication. The response includes token ID,
  timestamp, bids/asks, tick size, and minimum order size; prices and sizes are
  decimal strings. Parse exact values and validate the requested token ID.
- Treat outcome token IDs as market metadata, not as equivalent to Susquehanna
  contract IDs. Validate outcome labels/rules independently. Build the best
  executable prices from the book levels; do not substitute a displayed
  midpoint or last-trade price.
- Public market-channel feeds are distinct from authenticated user/order
  channels. Do not add private account or trading functionality under the
  guise of improving reference data.
- The offline discovery parser requires explicit binary outcome token IDs from
  either `clobTokenIds` or outcome-labeled token metadata and rejects conflicts.
  REST snapshots and market-channel `book` events parse into the same exact-
  decimal DTO. The pure synchronizer invalidates a book on a relevant
  `price_change` because the documented payload does not establish whether its
  `size` is absolute depth or a delta; unrelated-token changes leave it intact.
  A new full book event restores synchronization. No transport or automatic
  resubscription is implemented.

Official references: [Prices and order books](https://docs.polymarket.com/market-data/prices-order-books),
[Discover markets](https://docs.polymarket.com/market-data/discover-markets),
[Real-time data](https://docs.polymarket.com/market-data/realtime-data),
[Prices and orderbook concepts](https://docs.polymarket.com/concepts/prices-orderbook).

## Susquehanna

The current official OpenAPI reference was inspected on 2026-09-29. It defines
HTTP bearer authentication using an API key, accepted as `Authorization: Bearer`
or `X-API-Key`; there is no key handling or transport in this offline adapter.
The public changelog says market, trade, and account data are served through app
endpoints enforcing privacy and tournament-membership controls, not the public
database API. Read-only parsers cover `GET /tournaments/{slug}/markets`,
`GET /tournaments/{slug}/portfolio/positions`, and `GET /account`; the latter
validates the response but retains only the numeric balance, discarding profile
fields. HTTP status classes for unauthenticated, forbidden/wrong-scope, missing,
valuation conflict, rate-limited, and temporary-unavailable outcomes are
classified without parsing or logging response bodies.

`GET /tournaments/{slug}/markets/{id}` includes tournament-scoped orderbook
levels and reported best prices. The parser checks reported best bid/ask against
the supplied levels and keeps fractional sizes as `Decimal`. That response has
no documented book event timestamp; it is parsed for read-only inspection but
not promoted to a healthy freshness-sensitive canonical quote.

The docs describe tournament markets as a distinct scoped view with tournament-
specific exchange prices; never fall back to global `latestPrice` or infer
mapping equivalence from market titles. Tournament positions carry FIFO lots and
can return 409 when held exchanges have no valuation. Keep contract/rule
interpretation separate from parsing. The settlement guide notes control
questions/runoffs can require manual settlement; no parser infers an outcome
from a market label. Restricted admin endpoints are out of scope.

Official references: [API docs](https://sig.thesuper.market/api/v1/docs),
[API changelog](https://sig.thesuper.market/docs/changelog?page=2),
[Tournament guide](https://sig.thesuper.market/docs/tournaments-and-organizations),
[Settlement guide](https://sig.thesuper.market/docs/settlement-and-payouts).

## Next offline work and gates

1. Confirm Kalshi sequence scope and complete Polymarket stream recovery
   semantics before connecting transports.
2. Refresh each market's metadata and settlement rules before approving any
   mapping; parser success does not confer market equivalence.
3. Preserve fractional venue sizes as exact decimals at the adapter boundary;
   do not round them into the current whole-share domain quantity. Resolve that
   domain decision before converting such sizes into canonical quantities.
4. Keep all work deterministic/offline. Live authenticated reads need a separate
   explicit setup; order creation, cloud resources, and public services retain
   their existing safety gates.
