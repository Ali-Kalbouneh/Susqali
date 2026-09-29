# MACRO CHECKPOINT MACRO-FOUNDATION-01: Reproducible project foundation

Status: **PASS WITH LIMITATIONS — review completed; follow-up fix applied**.

## Completed capability

Installable Python package with pinned runtime/dependencies, immutable validated
configuration, no live submission capability, exact domain types, offline research
mapping validation, deterministic synthetic observation replay, and shared local/CI
checks. Both MICRO foundation checkpoints passed. The original research snapshot
and authoritative specification remain unchanged.

## Suggested personal review order and key files

1. `src/susqali/operations/config.py`: mode rejection, zero risk caps, public output
   allow-list, no credential loading. Compare `config/defaults.toml` and `risk.toml`.
2. `src/susqali/domain/values.py` and `events.py`: price precision, quantity bounds,
   complement/cost arithmetic, timestamp/freshness assumptions.
3. `src/susqali/simulation/replay.py` and `tests/fixtures/replay/README.md`: diagnostic
   output only, duplicate/sequence failures, explicit evaluation clock.
4. `src/susqali/research/mappings.py`: research consistency versus live approval.
5. `scripts/check.py`, `scripts/wheel_smoke.py`, `.github/workflows/checks.yml`,
   and the targeted tests alongside each subsystem.

## Automated, replay, and failure tests

172 tests pass. Strict mypy checks 24 Python files; Ruff formatting/lint pass.
Measured aggregate statement/branch coverage: 99.72%; domain, configuration,
mapping audit and replay modules: 100%. Synthetic replay matches its saved input,
configuration, and result digests; restarting in fresh processes and changing
Python hash seeds preserves output. A built wheel runs in a clean isolated
environment and rejects live mode. The dependency audit reported no known
vulnerabilities. Secret-boundary scan passes without printing matching values.

Personal review found replay event IDs were deduplicated without venue/market
scope. Fixed in `simulation/replay.py`; regression cases now verify equal raw IDs
across venues and markets remain distinct while duplicates inside the same stream
remain idempotent. The revised full gate passes; replay version and saved result
digest were advanced to `foundation-observer-v2`.

Failures exercised: incorrect types/precision, NaN/infinity, naive/future timestamps,
stale/down sources, incomplete/crossed quotes, missing files, malformed/truncated
JSON, duplicate keys, conflicting duplicate events, backwards clocks, sequence gaps,
mapping ID reuse and CSV drift. A bounded 10,000-event synthetic replay measured
0.255 seconds / 5,894,449 bytes peak traced Python memory on this Mac (diagnostic,
not a production latency or total RSS benchmark).

## Known limitations

- GitHub CI is configured to run the same checks; no remote run has occurred.
  Files remain local and uncommitted. Linux CI results are unverified.
- Replay observes synthetic quotes; no strategy, valuation, sizing, accounting,
  fill simulation, real feed, order routing, or production storage is implemented.
- There is no persistent state to migrate/recover. Restart checks only cover
  stateless deterministic replay; live order recovery remains a later checkpoint.
- Internal millionth prices and whole-share quantities do not assert venue tick
  precision or minimum size. Those require current official API verification.
- Mapping byte hashes do not verify live rules. All mappings remain live-disabled.
- Secret scanning uses limited high-confidence patterns; arbitrary secrets in
  prose cannot be ruled out. Future adapter payload logging needs dedicated tests.

## Specific personal-review questions

Please inspect the highest-risk files above. Are the numeric/time invariants and
the distinction between a usable observation and trading authority clear? Are
there assumptions you want changed before the market-data adapters build on them?

## Work that can continue while review is pending

Phase 1 official API/rule research, public-data schema/fixture planning, and
independent offline adapter tests can continue. A pending foundation review does
not block that work or approve later trading gates.

## Actions still blocked

Using account credentials until the user authorizes/setup is complete; live or
canary order submission; higher live risk limits; paid cloud resources; public
services; and Kalshi/Polymarket execution all retain their separate approval gates.
