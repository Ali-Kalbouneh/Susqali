# MACRO-DATA-01 — Read-only data-plane review

Date: 2026-09-29. Automated result: **PASS WITH LIMITATIONS**. Personal review:
**ACCEPTED WITH LIMITATIONS** by the user on 2026-09-29. This is an offline
replay checkpoint only; it is not live data-plane readiness.

## Scope demonstrated

- Pure adapters parse fixture-validated discovery and book/position schemas for
  Kalshi, Polymarket, and Susquehanna.
- A synthetic explicit mapping assigns each venue observation to one
  `MarketKey`; names and titles are not used to infer equivalence.
- Canonical quotes preserve fractional venue depth as bounded `Decimal`.
- Sanitized, synthetic recorded integration fixtures invalidate state on
  disconnect/gap/change and restore it only from a replacement full snapshot.
  Invalid/stale observations cannot be retrieved as synchronized quotes.
- No order submission capability, credentials, private account logging, network
  transport, or external state changes are present in this checkpoint.

## Automated verification

Run `.venv/bin/python scripts/check.py`. It covers formatting, lint, strict type
checking, unit/contract/integration tests, coverage, secret boundary scanning,
configuration/mapping diagnostics, and deterministic replay. The data-plane
integration fixture is synthetic and sanitized, not captured from live venues.

## Limitations and gates

- Susquehanna's documented market-detail orderbook has no book event timestamp.
  Its normalized observation is retained for diagnostics with `DEGRADED` status
  and is never returned as a fresh canonical quote.
- Kalshi's public docs show `seq` but do not define its scope. The tested fold is
  one market per subscription and fails closed on gaps.
- Polymarket's `price_change` schema does not define a sequence cursor or size
  semantics. The affected token is invalidated until a new full book snapshot.
- Only offline synthetic recordings are covered. No captured venue recording,
  WebSocket/HTTP transport, reconnect loop, real credential, or remote CI run is
  included. “Recovery” here means deterministic state invalidation and
  resnapshot in the replay fold, not network reconnect behavior.
- The configured mapping artifact has not been refreshed; the integration test's
  mapping is explicitly synthetic and grants no market authority.

This result does not authorize authenticated operation, live order placement,
market mapping activation, paid infrastructure, or deployment. Those gates stay
closed regardless of review outcome.

## Reviewer prompt

Please personally review the parser contracts, synchronization policy,
synthetic mapping boundary, and stated limitations. Flag any place where a
degraded Susquehanna observation or synthetic mapping could be mistaken for a
validated live quote. Review is not authorization to enable credentials or
submit orders.

## Review outcome

The user reviewed and accepted this checkpoint as documented, including its
synthetic replay and no-live-readiness limitations. No additional review notes
or scope changes were supplied. This acceptance does not approve authenticated
venue access, live mappings, transport deployment, or order placement.
