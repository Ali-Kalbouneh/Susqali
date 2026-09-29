# Decision log

## 2026-09-29 — D001: reproducible offline foundation

Use Python 3.13.15 and uv 0.12.20, both pinned. Keep runtime dependencies empty;
use standard-library TOML, frozen dataclasses, decimal arithmetic, and JSON.
Development dependencies are resolved once into a hash-bearing lockfile. Choose
this over introducing an async framework or live adapter before domain contracts
and replay are established. The installed system Python 3.11.9 is only used to
bootstrap uv; application checks use the pinned isolated interpreter.

## 2026-09-29 — D002: Phase 0 has no submission capability

RESEARCH extends the specification's mode enum to retain `.env.example`
compatibility. CANARY and LIVE parse as known modes but are rejected at the
configuration boundary. Both exposure caps must equal decimal zero. No credential
loader or order client is implemented, and no environment flag grants authority.
Implement real risk limits only with the later risk checkpoint and approval gates.

## 2026-09-29 — D003: preserve the mapping snapshot and its provenance

Leave the original JSON/CSV unchanged; audit them and identify them by byte hashes.
The specification permits all 224 direct mappings after fresh validation; the
older report/registry marks four control legs for manual review. Preserve that
research flag without silently narrowing or expanding the specification's future
live policy. Every mapping currently has zero live authority. Do not infer contract
identity from ticker spelling (including the unusual Kentucky `SENATELA` ticker).
Metadata/rule validation is a Phase 1 prerequisite, not a claim made by this audit.

## 2026-09-29 — D004: small offline checks before venue integration

Require strict typing, formatting/linting, property tests, an offline secret-boundary
scan, and coverage with branch measurement. The initial coverage floor is 90%.
CI also builds the artifact and audits locked third-party dependencies using public
advisory data. A successful foundation gate does not count as venue contract,
financial, account-recovery, shadow, or canary validation.

## 2026-09-29 — D005: canonical numeric/time scope

Store canonical binary prices as integer millionths and nonnegative whole shares
as signed-64-bit-bounded integers. Reject floats, implicit rounding, scientific
notation in decimal input, and unsupported precision. Exact notional construction
does not depend on ambient Decimal precision. These are internal representations;
each venue's tick size and quantity semantics must be verified in Phase 1. Future
fractional-quantity support requires an explicit reviewed domain extension.

Canonical quote events store UTC event and receipt time separately. Freshness
requires both ages within the configured bound and rejects future timestamps.
The foundation replay will inject evaluation time and produce observation/rejection
diagnostics only. Financial strategies and executable order intents remain Phase 2.

## 2026-09-29 — D006: build/CI verification scope

Run the same offline gate locally and in the checked-in GitHub workflow. Pin
third-party Actions by commit, with dependency-update configuration. No remote CI
success is claimed before a push/workflow run. Test the built wheel separately in
a temporary environment with no runtime dependencies, out of the source directory.
Keep dependency advisory requests separate from offline tests; public advisory
availability is required for that networked gate and never silently skipped in CI.

Tooling references checked during implementation:
[uv locking/syncing](https://docs.astral.sh/uv/concepts/projects/sync/),
[uv CI integration](https://docs.astral.sh/uv/guides/integration/github/), and
[Hypothesis settings](https://hypothesis.readthedocs.io/en/latest/reference/api.html#hypothesis.settings).

## 2026-09-29 — D007: replay deduplication identity is stream-scoped

An upstream replay event ID is not assumed globally unique. Deduplicate only
within `(venue, venue_market_id, event_id)`; preserve same-stream identical
retransmissions as idempotent, and reject conflicting duplicates within that
scope. Equal raw IDs from distinct venues or markets are independent events.
Because this changes deterministic replay output metadata, increment the replay
implementation version and refresh the saved result digest. Regression tests
cover collisions across venues and markets.

## 2026-09-29 — D008: public-data preparation remains offline

Phase 1 begins with official-doc-backed fixtures and pure parsers, not live
connections. Kalshi WebSocket authentication is a future read-only setup gate;
Polymarket public book data remains unauthenticated and distinct from private
user/order channels. Retain venue fractional sizes exactly at adapter boundaries
until a reviewed domain representation exists; never round into whole shares.
Details and source links are in `docs/api-readiness.md`.

## 2026-09-29 — D009: Kalshi state is parsed without a live transport

Keep discovery parsing and book state application pure and offline. Preserve
fixed-point venue sizes as `Decimal`; derive executable YES ask from the
complement of the best NO bid. Reject malformed/duplicate levels, crossed
books, market/subscription mismatch, and sequence gaps without changing the
prior state. Current code assumes one market per subscription for its
contiguous-sequence fold; confirm sequence scope and implement documented
resnapshot recovery before any live connection. The fixture and tests do not
prove live compatibility; see `docs/api-readiness.md`.
