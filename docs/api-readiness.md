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

## 2026-10-01 live read-only update (supersedes timestamp/transport notes above)

The current [Susquehanna API reference](https://sig.thesuper.market/api/v1/docs)
was fetched directly and its embedded OpenAPI inspected. `BookVersion` on
`TournamentExchangeWithOrderbook.asOf` supplies `sequence` and engine capture
clock `at`; null denotes a database read without a version. Live scoped detail
also returned `thumbnailUrl`. These additions are validated. Engine snapshots may
normalize healthy; legacy/database snapshots remain degraded. Freshness rejects
future/stale times. Snapshot versions are retained in the DTO, not interpreted
as contiguous delta cursors.

Authorized Secrets Manager retrieval and authenticated scoped book/positions
GETs succeeded. Secret and raw account responses stayed in memory. A three-poll
fail-closed shadow smoke passed; it is not sustained readiness or reconciliation.

[Gamma market detail](https://docs.polymarket.com/api-reference/markets/get-market-by-id)
documents encoded `outcomes`; an actual public response confirmed this shape.
The parser now validates Yes/No labels and token orientation. The Python public
GET probe returned 403 for both reference venues; it treats these as down, with
no automatic mapping activation. Kalshi metadata schema remains unvalidated;
no live reference-book or streaming health claim is made.

[Kalshi book docs](https://docs.kalshi.com/api-reference/market/get-market-orderbook)
currently document `orderbook_fp.yes_dollars/no_dollars` for REST, distinct from
our existing WebSocket snapshot format. Do not feed REST responses into the
stream parser or invent server timestamps. Current tournament guide was also
checked; live deployment and order semantics require their own full revalidation.


## 2026-10-01 authenticated WebSocket update

This supersedes earlier claims that no authenticated transport exists or that
Kalshi source timestamps are mandatory. The user authorized existing Secrets
Manager fields for bounded read-only pilots. No secret values are persisted.

[Kalshi's official WebSocket quick start](https://docs.kalshi.com/getting_started/quick_start_websockets)
documents primary and shared production hosts and the signed handshake path.
The primary returned 403; the documented shared host authenticated and delivered
a snapshot. RSA-PSS SHA256 and Ed25519 signing are tested independently. The
observed snapshot omitted sending_ts_ms; its quote remains degraded. Contiguous
delta/reconnect behavior is tested synthetically; no live delta was observed.

The current [Susquehanna OpenAPI](https://sig.thesuper.market/api/v1/docs)
documents POST /realtime/token, private tournament market topics, market_batch
revisions and authoritative REST resynchronization. The driver uses the documented
[Supabase protocol](https://supabase.com/docs/guides/realtime/protocol), private
market join, heartbeat acknowledgements and periodic REST refresh. Token
destinations are restricted to HTTPS Supabase project hosts; redirects fail.
The live private join succeeded and seven engine-versioned REST samples were
healthy during 35 seconds, without pushed market updates. Personal order/fill
channels are not subscribed. Both sockets close at the bounded deadline.

This remains one-market read-only evidence. Polymarket live streaming, fresh
metadata/rule checks, durable capture and real reconciliation remain unfinished.
No mapping approval, order authority, deployment or MACRO-SHADOW-01 claim.


## 2026-10-01 public Polymarket stream update

[Official realtime data docs](https://docs.polymarket.com/market-data/realtime-data)
were checked for raw public market frames, subscription scope and PING/PONG.
The driver now uses the public CLOB market WebSocket without credentials; it
accepts raw book events and bounded initial arrays. SDK envelopes remain supported
by the pure parser. Relevant price changes recover through full resubscription;
continuous incremental depth semantics remain unverified.

Identifying the Python HTTP client honestly as Susqali resolved Gamma/CLOB REST
403 responses for the pilot; Kalshi public REST metadata still fails closed.
Fresh ID/title, binary labels and open/orderbook state gate token subscription.
The final standard 25-second public pilot received three snapshots, two planned
resyncs and zero faults. Optional feature broadcasts are disabled after a separate
condition mismatch; unknown scope continues to fail closed. No mapping approval,
private account channel, sustained worker or whole-system shadow readiness.
