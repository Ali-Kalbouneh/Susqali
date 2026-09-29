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
  deltas with sequence information. Adapter work must test snapshot-before-delta,
  sequence gaps, reconnect/resnapshot, and exact string/decimal parsing before
  emitting canonical observations.
- The offline Kalshi adapter currently parses nested event discovery and the
  documented orderbook snapshot/delta message shapes. Its state fold is
  deliberately one-market-per-subscription and rejects any non-contiguous
  sequence. Before a live adapter relies on that assumption, validate the
  sequence scope against the current protocol and make gap recovery request a
  fresh snapshot; no transport/reconnect implementation exists yet.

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

Official references: [Prices and order books](https://docs.polymarket.com/market-data/prices-order-books),
[Discover markets](https://docs.polymarket.com/market-data/discover-markets),
[Real-time data](https://docs.polymarket.com/market-data/realtime-data),
[Prices and orderbook concepts](https://docs.polymarket.com/concepts/prices-orderbook).

## Susquehanna

The official changelog dated 2026-09-19 says markets/trades/account information
is no longer served through the public database API and is instead served via
application endpoints enforcing privacy and tournament-membership controls.
Accordingly, treat membership-scoped and account data as authenticated and
out-of-scope until the user's direct setup at the relevant later stage. Keep
contract/rule interpretation separate from parsing. The tournament and
settlement guides also make clear that control questions/runoffs can require
manual settlement; no parser should infer final outcomes from a market label.

Official references: [API docs](https://sig.thesuper.market/api/v1/docs),
[API changelog](https://sig.thesuper.market/docs/changelog?page=2),
[Tournament guide](https://sig.thesuper.market/docs/tournaments-and-organizations),
[Settlement guide](https://sig.thesuper.market/docs/settlement-and-payouts).

## Next offline work and gates

1. Add versioned, sanitized fixtures for discovery, book snapshot, delta, and
   reconnect/failure cases; fixtures must not contain account data or secrets.
2. Implement venue DTO parsers with strict field sets, bounded payloads, exact
   decimal strings, and explicit venue/token identifiers. Keep adapters
   separate from canonical domain and strategy logic.
3. Preserve fractional venue sizes as exact decimals at the adapter boundary;
   do not round them into the current whole-share domain quantity. Resolve that
   domain decision before converting such sizes into canonical quantities.
4. Keep all work deterministic/offline. Live authenticated reads need a separate
   explicit setup; order creation, cloud resources, and public services retain
   their existing safety gates.
