# Checkpoint log

## 2026-10-01 — MICRO-SIM-02: single-step simulated bot prototype

Status: PROTOTYPE; MACRO-SIM-01 NOT COMPLETE. Added a research-only path from validated
three-venue state through financial decision/risk/timing, simulated Susquehanna
order lifecycle, conservative fill model, Decimal cash/position accounting,
gross scenario P&L, and durable snapshot recovery. A saved baseline is reproduced in
a fresh Python process. No network path or live execution authority is present.

Key files: `src/susqali/simulation/bot.py`, `src/susqali/simulation/fills.py`,
`src/susqali/execution/state_store.py`, and
`tests/integration/test_bot_simulation.py`.

Verification: `scripts/check.py` PASS (806 tests, 96.71% branch-aware aggregate
coverage, 95% floor; Ruff, strict mypy on 79 source/test files, secret scan,
configuration and mapping audits, and deterministic replay). Integration
baseline: `tests/baselines/bot-simulation-v1.json`. Durable storage reopen,
checksum corruption, stale-snapshot, and fill-ID mismatch paths are tested.
Performance/latency profiling was not run; all feeds and execution are synthetic
offline fixtures, not real venue contract tests.

Review guide: inspect `simulation/bot.py` first (side conversion, fill and P&L),
then `execution/state_store.py` (durability and fail-closed recovery), then the
baseline and integration test. Questions: should commission/settlement fees be
modeled before any strategy P&L is trusted? Is caller-supplied authoritative
snapshot provenance sufficient for the later adapter boundary?

Known limits: single-step synthetic integration rather than a sustained
multi-market market-data stream; queue/fill assumptions are models; no venue
response parser or authenticated account synchronization feeds the SQLite store;
no real/sandbox order endpoint was called. This does not satisfy canary or live
readiness. Next independent work: recorded multi-step simulation, net cost accounting,
and failure/performance evidence required before MACRO-SIM-01 can pass.

## 2026-10-01 — MICRO-EXEC-03: durable account reconciliation primitives

Status: PASS WITH LIMITATIONS LOCALLY. Added checksummed, append-only SQLite
snapshots for competition balance, positions, orders, and stable fill ledgers.
Snapshots recover after store reopen; duplicate source IDs are idempotent only
when payloads match; conflicting IDs, stale snapshots, malformed records, and
checksum failures fail closed. Exact comparison separately reports balance,
position, and order/fill agreement. SQLite uses WAL and full synchronous commits.

Verification: `scripts/check.py` PASS (805 tests, 96.98% branch-aware aggregate
coverage, 95% floor; Ruff, strict mypy on 75 source files, secret scan, config,
mapping audit, and deterministic foundation replay). Restart, idempotency,
stale-write, exact-fill mismatch, and corruption cases are tested.

Limitations: offline storage primitives only. Venue freshness/authority, order
response parsing, complete fill history, and feeding an authoritative account
snapshot remain caller responsibilities. No credentials, network calls, or live
orders were used; this does not authorize execution. Next: MACRO-SIM-01.

## 2026-09-30 — MACRO-ALPHA-01: broader profit-opportunity suite

Status: PASS WITH LIMITATIONS. Personal review pending. Completed the research-only
candidate and hypothesis pipeline for internal complement, complete-set, logical
bound, stale-quote, maker, and reference-relative signals. Multi-leg detectors
record negative partial-fill scenarios unless the caller declares bounded
legging. A follow-up review corrected maker capacity to use explicit proposed
size rather than unrelated displayed depth.

Changed capability: pure detectors and candidate contract in
`src/susqali/research/opportunities.py`; hypothesis scoring/status registry in
`src/susqali/research/hypotheses.py`; synthetic detector-to-registry integration
in `tests/integration/test_opportunity_research.py`; unit tests; review guide
`docs/review-macro-alpha-01.md`.

Automated validation: `.venv/bin/python scripts/check.py` PASS; 469 tests,
97.14% branch-aware aggregate coverage (95% required), 100% measured statement
and branch coverage for both Alpha modules; Ruff and strict mypy on 51 files;
secret scan, configuration/mapping diagnostics, and saved foundation replay all
pass. Repeated synthetic Alpha inputs yield identical candidate/registry records.
No venue contracts or network transport were changed, so no current venue API
contract call was required for this offline checkpoint.

Limitations: no tournament out-of-sample observations, sustained shadow run,
empirical fill attribution, calibrated fill probability, opportunity risk engine,
order intent, persistent history, or execution path. Relationship and promotion
evidence inputs are caller declarations, not independently authenticated. No
detector is profitable/approved; all remain research-only. Local resource/soak
and remote CI were not run. See the focused manual guide for risks and questions.

Review status: PENDING_USER_REVIEW. Suggested personal review order:
`opportunities.py` payoff math and partial fills → `hypotheses.py` score and
authority transitions → integration test → D017–D019. Specific questions are in
`docs/review-macro-alpha-01.md`. Safe independent work continuing: MICRO-RISK-01.
Blocked: any strategy promotion, canary/live, credential use, mapping approval,
or order submission. The checkpoint changes are committed locally; no remote
push or GitHub CI run has occurred.

## 2026-09-30 — MICRO-REVIEW-01: Alpha, risk, and timing review corrections

Status: PASS LOCALLY; personal Alpha macro review remains pending. Reviewed the
staged risk/portfolio/timing modules and committed Alpha implementation. Fixed:

- immutable collection boundaries for hypothesis registries, candidates, and
  portfolio inputs; new hypotheses can be registered after prior transitions;
- explicit Decimal contexts for detectors, research ranking, and portfolio math;
- version-2 candidate IDs hash all material candidate fields and evidence instead
  of concatenating the first source ID; intent IDs include strategy and market;
- complete-set scenarios now bound partial fills of multiple losing legs;
- missing group assignments or caps reject portfolio assessment;
- timing keeps a persistence anchor and last-observation watermark independently
  of its bounded snapshot window; failed prerequisites reset only the streak;
- timing and maker/taker gates require edge strictly above the floor, accept
  negative edge as a valid rejection input, and reject zero proposed quantity;
- corrected malformed JSON in discovery tests so semantic checks are exercised.

Changed files: `src/susqali/domain/arithmetic.py`, research hypotheses/opportunities,
risk engine/portfolio, strategy timing, corresponding unit/property tests,
Polymarket discovery contract tests, and project review/status records.
Verification: `.venv/bin/python scripts/check.py` PASS: 541 tests, 97.80% aggregate
coverage, strict mypy on 60 files, formatting/lint, secret scan, configuration and
mapping diagnostics. Research/risk/timing modules have 100% measured statement
and branch coverage. Saved foundation-v1 replay is unchanged; new regressions
cover hostile Decimal contexts, immutable inputs, transitioned registry updates,
identity collisions, timing reset/persistence, and exhaustive partial-fill subsets
for 3–5-leg examples.

`.bootstrap-venv/bin/uv build --offline --no-build-isolation --cache-dir .uv-cache`
and `.venv/bin/python scripts/wheel_smoke.py --uv .bootstrap-venv/bin/uv` PASS:
installed-wheel replay matches the saved baseline and live mode is rejected.
Strict hash-verified pip-audit: no known vulnerabilities. Remote CI will be
reported on the pull request; local evidence is not a remote CI claim.

Limits: these are research-only pure modules, not an integrated trading pipeline.
Each configured group kind requires an explicit assignment for every held or
proposed market, and every assigned group requires a cap. Empty memberships and
caps mean no concentration axes are configured; semantic completeness and joint
outcome verification still require an external validated source. Timing callers
must retain separate history per market/strategy and use immutable startup policy.
No durable reservation, account reconciliation, venue operation, or live authority
is introduced. Next: reviewed financial-pipeline integration behind existing gates.

## 2026-09-30 — MICRO-RISK-01: order, contract, and balance limits

Status: PASS. Added pure exact-Decimal checks for binary-buy worst-case loss,
maximum order notional, cumulative per-contract exposure, and minimum remaining
free balance. A rejected request reports every binding limit and leaves the
snapshot unchanged; boundary tests cover exact-limit approval and one-unit
overages. These checks only assess a proposed request—they do not resize it,
persist reservations, approve a strategy, or submit an order.

Changed: `src/susqali/risk/engine.py`, `src/susqali/risk/__init__.py`,
`tests/unit/test_risk.py`, and implementation/decision records. Verification:
`.venv/bin/python scripts/check.py` PASS; 494 tests, 97.27% aggregate coverage;
the risk module has 100% measured statement/branch coverage; Ruff and strict
mypy on 54 files pass, as do the secret scan, configuration/mapping diagnostics,
and saved deterministic foundation replay. This checkpoint is uncommitted; no
remote CI has run. Next: MICRO-RISK-02 portfolio scenarios and clustered exposure.

## 2026-09-30 — MICRO-RISK-02: portfolio concentrations and scenario loss

Status: PASS LOCALLY (research-only assessment). Added immutable position,
cluster-membership, joint-outcome, portfolio-limit, and decision records in
`src/susqali/risk/portfolio.py`. The pure assessor can stress the current book
or a proposed position against explicit joint YES/NO scenarios; it nets actual
scenario payoffs rather than summing standalone maximum losses. Gross exposure
and configured group caps are conservative sums by caller-supplied race, state,
chamber, office, party, factor, candidate, event, or construction group. It also
checks equity drawdown, session loss, and an active kill switch, and rejects if
scenario coverage is absent or not declared verified.

Verification: `.venv/bin/python scripts/check.py` PASS; 507 tests, 97.45%
branch-aware aggregate coverage (95% floor), Ruff format/lint, strict mypy on 56
source files, secret scan, configuration/mapping diagnostics, and deterministic
foundation replay. The portfolio module has 100% measured statement/branch
coverage. No remote CI was run. Scenario completeness and group assignments are caller
assertions; this is not connected to current market metadata, account state,
strategy, or execution. Durable reservations, open-order/depth/slippage/API/
reconciliation controls, and an operational kill-switch source are not included.
All live/execution gates remain blocked. Work is local and uncommitted. Next:
MICRO-STRATEGY-01 decision timing and maker/taker policy.

## 2026-09-30 — MICRO-STRATEGY-01: decision timing and execution policy

Status: PASS LOCALLY (non-submitting research policy). Implementation in
`src/susqali/strategy/timing.py` adds explicit
decision prerequisites, distinct-snapshot persistence and debounce gates,
deterministic non-submitting research intent records, depth-aware maker/taker
selection, and pure stale-order cancellation advice. Unit tests exercise these
behaviors. Current full gate: 517 tests pass, 97.63% branch-aware aggregate
coverage, strict mypy (59 source files), formatting/lint, secret scan,
configuration/mapping diagnostics, and deterministic replay pass. The strategy
module has 100% measured statement/branch coverage. Limitations: evidence flags,
edge-after-depth calculations, and displayed size are caller supplied; no
strategy, valuation, risk, account, or venue state is wired into this pure gate.
The suggested maker/taker result and stale-order reasons do not place, amend, or
cancel orders. No remote CI was run. Next: MACRO-FINANCE-01 financial decision
pipeline, with a personal review before any later safety-critical gate.

## 2026-10-01 — MACRO-FINANCE-01: normalized-state research decision pipeline

Automated status: PASS WITH LIMITATIONS. Composed synchronized canonical quotes,
the reference blend and uncertainty/edge calculations, explicit maker/taker
selection, per-order and joint-scenario portfolio risk, timing prerequisites,
and non-submitting research intents in `src/susqali/finance/decision.py`.
Rejections carry the relevant valuation/risk diagnostics where available. Every
proposal records the selected side, exact limit, quantity, per-share edge,
execution style, and both risk decisions. No execution endpoint exists in this
path.

Formula and payoff example: with 0.70 reference probability, 0.50 YES ask, 0.01
per-share cost and zero uncertainty aversion, YES edge is 0.19/share. Ten shares
cost 5.00; over explicit NO/YES outcomes, portfolio losses are 5.00 and 0.00.
This synthetic calculation is saved in `tests/baselines/finance-v1.json` and
`docs/review-macro-finance-01.md`. A second scenario test proves a pre-existing
NO position plus the proposed YES can net to zero worst-case loss under both
outcomes without the standalone-loss double count.

Verification: `.venv/bin/python scripts/check.py` PASS; 558 tests, 97.93%
branch-aware aggregate coverage; finance integration module 100% statement and
branch coverage; strict mypy on 64 source files, Ruff format/lint, secret scan,
config/mapping diagnostics, and the saved foundation replay all pass. Finance
replay also matches the saved formula baseline, is independent of quote arrival
order, and produced identical subprocess results under two `PYTHONHASHSEED`
values. Failure tests cover missing/stale inputs, uncertainty, mapping, edge,
depth, conflicting orders, order limits, group coverage, and scenario loss. The
fixed-input local microbenchmark averaged 0.75 ms per decision over 1,000 runs
with a 167,694-byte peak traced allocation; this is not a load/production SLA.
No venue contract changed, so no API docs were newly relied on; existing offline
contract tests passed. No remote CI ran.

Personal review status: PENDING_USER_REVIEW. Review the formula example,
YES/NO payoff and maker/taker assumptions, risk-cap interactions, and the caller
authority limitations in `docs/review-macro-finance-01.md`. Mapping approval,
quantity, account/portfolio state, group tags and joint-outcome completeness
remain caller supplied; maker fill probability is uncalibrated. No live-data,
shadow, order, fill, persistent reservation, or submission capability is
claimed. Safe independent work continues with MICRO-SIM-01.

## 2026-10-01 — MICRO-SIM-01: deterministic fill scenarios

Status: PASS LOCALLY. `src/susqali/simulation/fills.py` models marketable depth,
partial and missed fills, YES/NO complementary prices, maker limits that cross
into taker liquidity, and resting trade volume under explicit optimistic or
conservative queue assumptions. Only healthy/fresh Susquehanna quote projections
can fill; fractional depth/flow is floored to whole-share execution. Unit tests
cover stale/degraded/missing books, malformed evidence, and both queue bounds.
An integration assertion reconciles partial-fill shares and exact cash cost.
The simulator module has 100% measured statement/branch coverage.

Verification: `.venv/bin/python scripts/check.py` PASS; 570 tests, 98.01%
branch-aware aggregate coverage (95% floor), Ruff format/lint, strict mypy on 67
source files, secret scan, configuration/mapping diagnostics, and deterministic
foundation replay pass. The saved finance decision baseline remains reproducible.
No live feed, order endpoint, persistent portfolio ledger, fees, or settlement
accounting is included; this is a pure offline scenario tool. No remote CI ran.
Next: MICRO-EXEC-01 order state machine; live submission remains blocked.

## 2026-09-30 — MICRO-ALPHA-01: structural and microstructure detectors

Status: PASS. Added a typed, research-only opportunity record and pure detectors
for internal complements, complete sets, verified logical bounds, stale quotes,
one-sided inventory-aware market-making, and reference-relative value. Structural
detectors require explicit payoff verification; multi-leg candidates are not
marked payoff-guaranteed unless caller assumptions cover legging. A single binary
book cannot create a YES+NO arbitrage by complementing its own bid, so the
complement detector requires separately identified YES and NO listings.

Changed: `src/susqali/research/opportunities.py`,
`tests/unit/test_opportunities.py`, and implementation/decision records.
Verification: `.venv/bin/python scripts/check.py` PASS; 427 tests, 96.85%
branch-aware aggregate coverage; the opportunity module has 100% statement and
branch coverage. Ruff, strict mypy (48 files), secret scan, configuration and
mapping diagnostics, and deterministic foundation replay pass. The detectors
remain research diagnostics: no registry, sizing, order intent, fill validation,
or authority to promote is implemented. Next: MICRO-ALPHA-02 hypothesis registry.
These changes are uncommitted; remote CI has not run.

## 2026-09-30 — MICRO-ALPHA-02: strategy hypothesis registry

Status: PASS. Added immutable, versioned hypotheses with economic mechanism,
falsification test, required data, Decimal research-priority score, look-ahead,
multiple-testing and minimum-sample warnings, plus rejection/retirement reasons.
Registry transitions enforce research → shadow → canary → live-approved evidence
checks and prohibit constructing a registry directly with promoted entries.
Promotion flags are caller-declared evidence, not an authentication or user
approval system; this registry is not connected to execution and grants no
trading authority.

Changed: `src/susqali/research/hypotheses.py`,
`tests/unit/test_hypotheses.py`, and implementation/decision records.
Verification: `.venv/bin/python scripts/check.py` PASS; 468 tests,
97.14% branch-aware aggregate coverage; opportunity and hypothesis modules both
have 100% statement/branch coverage. Ruff, strict mypy (50 files), secret scan,
configuration/mapping diagnostics, and deterministic foundation replay pass.
No genuine tournament out-of-sample dataset, sustained shadow results, empirical
fill attribution, or live risk review exists; all hypotheses remain research.
Next: rigorous MACRO-ALPHA-01 validation, then independent risk work while any
review is pending. Changes remain uncommitted; remote CI has not run.

## 2026-09-30 — coverage floor raised to 95%

Per the user's direction, the branch-aware aggregate coverage gate is now 95%.
Added offline contract and state edge-case tests without excluding code from
measurement. `.venv/bin/python scripts/check.py`: PASS; 378 tests passed,
96.39% aggregate statement/branch coverage (95% required); Ruff formatting and
lint, strict mypy on 46 source files, secret-boundary scan, configuration and
mapping diagnostics, and deterministic replay all pass. Coverage remains a
test-quality measure, not evidence of live-data readiness or venue correctness.
Changes are uncommitted; remote CI has not run.

Records finalized at 2026-09-29T19:11:38Z. Tests ran locally on macOS arm64,
Python 3.13.15. Working tree is based on `df1af6c`; changes are not committed.

## MICRO-FOUNDATION-01 — repository skeleton

Date: 2026-09-29. Status: PASS.

Scope: Python packaging and lockfile, typed immutable public configuration,
secret boundaries, offline mapping validation, tests/static checks, CI, and
implementation records. Existing research files are preserved.

Changed files: `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
`.env.example`, `README.md`, `config/{defaults,risk}.toml`, `src/susqali/`,
`tests/`, `scripts/`, `.github/`, and the architecture/status/decision/checkpoint docs.

Verification:

- `.venv/bin/python scripts/check.py`: PASS; 75 tests, 99.39% aggregate
  statement/branch coverage; Ruff formatting/lint clean; strict mypy clean on
  18 Python files; secret-boundary scan clean; both diagnostic commands pass.
- `.bootstrap-venv/bin/uv build --offline --no-build-isolation --cache-dir .uv-cache`:
  PASS; wheel and sdist built. Archive inspected: only package/build metadata and
  README included; no local runtime, cache, credentials, or research account data.
- Mapping audit: 237 unique contracts, 117 races, 224 direct on both venues,
  220 checksum-eligible, 4 control-review flags, 13 exclusions, 0 live approved.

Defects found and fixed before continuing: CSV header typing corrected to
`Sequence[str]`; secret assignment scanner whitespace constrained to a line,
with a regression test for consecutive empty credential entries.

Replay dataset: not applicable to this skeleton checkpoint. Contract tests:
not applicable (no venue parsers). Dependency advisory scan and fresh-wheel
execution are additional requirements for the foundation MACRO checkpoint.
No known high-severity defect remains in the implemented scope. No live venue,
account, strategy, financial risk-approval, persistence, or execution capability
is claimed. MICRO review does not require user approval. Next: canonical domain
types with numeric/time property tests, then the synthetic replay baseline.

## MICRO-FOUNDATION-02 — canonical domain types

Date: 2026-09-29. Status: PASS.

Completed: immutable identifiers, explicit race/party keys, bounded integer prices
and whole-share quantities, exact decimal costs/complements, UTC timestamps, and
top-of-book quote events with explicit health and freshness. Zero/one probabilities,
zero/max quantities, malformed numbers, booleans masquerading as integers, naive
times, future timestamps, stale/unhealthy and crossed quotes are tested.

Changed: `src/susqali/domain/{values,events}.py`, `tests/unit/test_domain.py`,
and project records. `.venv/bin/python scripts/check.py`: PASS, 133 tests,
99.62% aggregate statement/branch coverage; both domain modules have 100% measured
coverage; strict typing passes on 21 files; formatting/lint, mapping audit, and
secret-boundary scan pass. Property checks use 200 deterministic examples per test.

Defects fixed during gate: postponed annotations required by forward type names;
negative-test typing suppressions narrowed to deliberate invalid arguments.
Replay/venue contract tests: not yet applicable. No venue precision or fractional
quantity support is implied by internal canonical units. No known high-severity
defect remains in this scope. Next: synthetic replay, isolated-wheel verification,
and the MACRO foundation review. No user approval is needed for this MICRO.

## MACRO-FOUNDATION-01 — reproducible foundation

Date: 2026-09-29T19:11:38Z. Automated status: PASS WITH LIMITATIONS.
Review status: REVIEWED_AND_FOLLOWUP_FIXED.

Completed: both MICRO checkpoints plus versioned synthetic observation replay,
baseline/failure tests, process-restart determinism, isolated installed-wheel
verification, and the manual review guide. Additional changed files:
`src/susqali/simulation/replay.py`, CLI replay integration, `tests/replay/`,
`tests/{fixtures/replay,baselines}/`, `scripts/wheel_smoke.py`, README/architecture,
CI, review guide, and project status records.

Commands/results:

- `.venv/bin/python scripts/check.py`: PASS, 172 tests; 99.72% aggregate
  statement/branch coverage; mypy clean on 24 files; Ruff and secret scan pass.
- `.bootstrap-venv/bin/uv sync --locked --offline --cache-dir .uv-cache` and
  `.bootstrap-venv/bin/uv lock --check --offline --cache-dir .uv-cache`: PASS.
- `.bootstrap-venv/bin/uv build --offline --no-build-isolation --cache-dir .uv-cache`:
  PASS; sdist and wheel; archive content inspected for excluded runtime/secrets.
- `.venv/bin/python scripts/wheel_smoke.py --uv .bootstrap-venv/bin/uv`: PASS;
  fresh environment, actual console entry point, baseline match, repeated process
  output equality, and live-mode rejection. Initially failed due to uv's default
  global cache permissions; the helper now disables cache use and passes.
- `.bootstrap-venv/bin/uv export --locked --no-emit-project --format requirements-txt --output-file artifacts/audit-requirements.txt --cache-dir .uv-cache --offline --quiet`
  and `.venv/bin/pip-audit --require-hashes --disable-pip --cache-dir .uv-cache/audit -r artifacts/audit-requirements.txt`:
  PASS; no known vulnerabilities found. Public advisory access required sandbox
  network approval. Package names/versions only, no venue credentials.
- Synthetic `foundation-v1` using replay implementation `foundation-observer-v2`:
  5 unique events, 1 duplicate, 2 observed,
  3 rejected, 0 orders. Input SHA-256
  `0266406c1dfdd0f772b092a1aca3be397e0b7732ec895840b9e398be51d8b3e8`;
  output SHA-256 `a7916329e8e529b6aca7a66c7e45d39d1c42430d99efa41b103bf10899ef63d4`.
- Failure injection and restart cases: malformed/truncated/oversized data,
  duplicate/conflicting IDs and JSON fields, wrong precision, stale/down/clock-skew
  quotes, incomplete/crossed books, sequence gaps, reversed evaluation time,
  CSV drift, missing files, plus fresh-process replay with hash seeds 1 and 93.
- Bounded synthetic stress: 10,000 unique observations, zero orders;
  0.255 seconds, 5,894,449 bytes peak traced Python allocation. This measures
  the in-memory observation fold only, not a live feed or total process memory.
- `git diff --check`: PASS; original specification and mapping artifacts unchanged.

Additional security review: runtime has no third-party dependencies or networking;
credentials are never loaded; config output is allow-listed; CLI parse errors do
not echo inputs; exposure caps stay zero; unknown or invalid data fail closed.

Scope limits: GitHub CI is configured but has not run remotely. No venue contract,
account state, migration, order recovery, financial strategy, or long-running feed
soak test is claimed. Those components do not exist yet. No high-severity known
defect remains in the implemented foundation. Coverage is diagnostic, not proof.

Personal-review guide: `docs/reviews/MACRO-FOUNDATION-01.md`. Review is complete;
it did not approve live orders or infrastructure. Phase 1 official API/auth
findings are recorded in `docs/api-readiness.md`. No keys are in use. Kalshi
WebSocket read-only integration will need a key if later authorized; live
submission retains a separate gate. Current next work is listed in
`docs/implementation_status.json`.

## MICRO-DATA-01 — Kalshi public-data contracts (offline slice)

Date: 2026-09-29. Status: IN PROGRESS.

Current implementation parses bounded nested-event discovery responses and
orderbook snapshots/deltas from sanitized official-schema fixtures. The pure
book fold preserves exact fractional sizes as `Decimal`, computes executable
YES bid/ask from YES/NO bid ladders, requires contiguous sequence updates for
one market per subscription, and leaves prior state unchanged on a rejected
delta. A pure sync-state now marks that book unusable, builds the documented
`get_snapshot` subscription-update command, blocks further deltas, and restores
sync only from a valid replacement snapshot. No live transport/reconnection is
implemented; sequence scope also remains to be confirmed before use. Sources/auth
caveats: `docs/api-readiness.md`.

No credential or network client is present. The incremental tests pass;
checkpoint status remains in progress until recovery semantics and the full
Phase 1 adapter scope are complete and reviewed.

Current offline gate: `.venv/bin/python scripts/check.py` passes with 223 tests,
98.03% aggregate statement/branch coverage, Ruff and strict mypy (30 Python
files); secret scan and existing config/mapping/replay diagnostics pass. The
Kalshi discovery parser is 94% and orderbook parser 95% branch-measured coverage.
No live venue calls, key access, or external state changes occurred.

Follow-up recovery verification: current official docs' `sending_ts_ms` field is
parsed for both snapshots and deltas. The synchronizer invalidates usability on
any rejected delta, produces an offline `update_subscription/get_snapshot`
request, ignores later deltas while desynchronized, and resumes only after a
valid same-market replacement snapshot. Local CI-equivalent gate now passes 223
tests at 98.03% coverage; Ruff, mypy, secret scan, and CLI diagnostics pass.

## MICRO-DATA-02 — Polymarket public-data contracts (offline slice)

Date: 2026-09-29. Status: IN PROGRESS.

Added pure parsers for Gamma binary-market details, public REST CLOB snapshots,
and market-channel full-book events. Outcome token identity must be explicit and
conflicting YES/NO metadata is rejected. Prices and fractional venue sizes remain
exact `Decimal`; best bid/ask are computed from levels, with last trade kept
separate. A relevant `price_change` invalidates the current token book because
the documented schema does not establish whether size means absolute depth or a
delta; unrelated tokens do not invalidate it. A valid full book restores state.
No transport, credentials, private channels, or live calls were added.

Synthetic sanitized fixtures and offline contract tests cover detail parsing,
REST/stream book parsing, executable quote calculation, token mismatch, malformed
levels, crossed books, and invalidation/recovery. Full local gate: 236 tests pass,
93.43% aggregate statement/branch coverage, Ruff/mypy/secret scan and CLI
diagnostics pass (34 source files type-checked). This does not complete either
MICRO-DATA checkpoint: Kalshi sequence scope and venue transport/reconnect
behavior remain unverified. Mapping rules also remain stale; no mapping is
approved for use.

## MICRO-DATA-04 — Canonical quote-state fold (partial)

Date: 2026-09-29. Status: IN PROGRESS.

Added a pure immutable fold keyed by venue and venue market ID. A healthy full
snapshot establishes/re-establishes stream state; subsequent canonical quote
updates require stable mapping identity and contiguous sequence. Gaps, unhealthy
updates, and conflicting redelivery invalidate the stream and suppress its quote
until a new snapshot. Freshness checks receive explicit caller time and never
read a wall clock. This is not venue transport, persistence, or cross-process
recovery; venue sequence scope remains unverified.

Full local gate at this point was 240 tests, 92.68% aggregate statement/branch
coverage. Current Susquehanna API schema findings and subsequent adapter work are
recorded below.

## MICRO-DATA-03 — Susquehanna read-only response contracts

Date: 2026-09-29. Status: COMPLETE (offline contract slice).

Retrieved and reviewed the official OpenAPI document embedded in the Scalar API
reference. The read-only adapter implements strict, bounded offline parsers for
tournament market pages, tournament FIFO positions, and account balance. All
JSON numeric values are decoded directly to bounded `Decimal`; fractional
quantities are preserved. `GET /account` profile fields are schema-validated
but discarded, retaining only the balance. HTTP outcomes classify auth, scope,
not-found, conflict/valuation, rate-limit, unavailable, and generic failures by
status only, without echoing bodies. No API key, transport, or live call exists.
Synthetic fixtures contain no actual profile or account data.

The local gate now passes 263 tests, 91.14% aggregate statement/branch
coverage, Ruff, strict mypy (39 files), secret scan, and CLI diagnostics. The
checkpoint covers parser/error contracts only; authenticated setup and transport
remain future work with user participation and safety review.

## MICRO-DATA-04 follow-up — recorded quote normalization

Added a separate canonical top-of-book event with bounded `Decimal` depth so
fractional venue size is not rounded into the foundation's whole-share replay
quantity. Pure boundary conversions now normalize Kalshi and Polymarket
validated books to canonical market-keyed quotes. Prices above canonical
millionth precision are rejected, not rounded. An offline integration test folds
the Kalshi snapshot/delta through a sequence gap and resnapshot and folds a
Polymarket full book through price-change invalidation and full-book recovery.
The test uses synthetic fixtures. Susquehanna tournament market-detail orderbook
levels are now parsed and internally cross-checked, but the API response contains
no book timestamp and therefore is not promoted to a healthy freshness-sensitive
canonical quote. There is still no live transport, production mapping, or claim
of end-to-end data-plane readiness.

Current full local gate: 277 tests pass, 90.83% aggregate statement/branch
coverage, Ruff and strict mypy (41 Python files) clean, secret scan and CLI
diagnostics pass. `MICRO-DATA-04` was extended to all-venue canonical quote
normalization and deterministic recovery integration; its live-transport
limitations remain.

Reviewer follow-up strengthened the integration check to require recovered
Kalshi and Polymarket snapshots to pass the explicit freshness gate, while the
recovered Susquehanna diagnostic observation remains rejected. The focused
integration file passes (5 tests); the full gate remains 277 passing tests.

## MACRO-DATA-01 — End-to-end read-only data plane (offline replay)

Date: 2026-09-29. Automated status: PASS WITH LIMITATIONS. Personal review:
PENDING.

The integration replay normalizes synthetic Kalshi, Polymarket, and
Susquehanna market-detail observations onto one explicit `MarketKey`. It
demonstrates healthy fresh canonical quotes for Kalshi and Polymarket, retains
Susquehanna's parsed quote only as a degraded diagnostic observation (the
documented detail schema has no source timestamp), invalidates all venue state
on stream loss, and restores state only from replacement full snapshots. No
trading capability is required or present. The fixtures and mapping are
synthetic; no captured venue recording, transport/reconnect loop, credentials,
live mapping approval, or remote CI is included. Thus the checkpoint passes
for the offline replay scope only and does not establish live data-plane
readiness.

User review outcome: ACCEPTED WITH LIMITATIONS on 2026-09-29. The user accepted
the offline-replay scope and recorded limitations; this does not authorize
authenticated access, live mapping activation, deployment, or order placement.

Full local verification: 277 tests passed; 90.83% aggregate statement/branch
coverage; Ruff, strict mypy (41 Python files), secret scan, config/mapping
diagnostics, and deterministic foundation replay passed. See
`docs/reviews/MACRO-DATA-01.md` for the personal review prompt and limits.

## MICRO-FINANCE-01 — Half-complete reference valuation

Date: 2026-09-29. Status: COMPLETE (research-only pure function).

Added `susqali.valuation.reference` for per-venue executable top-of-book
midpoints, timestamp freshness filtering, explicit configurable venue weights,
and a Decimal log-odds blend for Kalshi and Polymarket. Both quote timestamps
must be fresh and not future-dated; degraded/stale/incomplete/locked/crossed or
zero-depth books are excluded. Inputs must share one explicit canonical market,
and duplicate venue inputs are rejected. Susquehanna is intentionally not a
reference input because its current book observation is untimestamped and
degraded. The weight model is a documented initial proxy:

`min(bid_depth, ask_depth) * exp(-max(event_age, receipt_age)/tau) * reliability / ((spread/2)^2 + epsilon)`

Every model constant is required through a typed immutable config; the module
has no implicit tuning defaults. Decimal log-odds use caller-configured
precision and preserve complement symmetry. This is not a calibrated fair
value, executable edge, uncertainty band, strategy, sizing function, or trade
authority. The next planned checkpoint is MICRO-FINANCE-02.

Hand-calculated tests verify the symmetric 25%/75% equal-weight blend and a
single-venue midpoint. A Hypothesis property test verifies complementary
equal-weight inputs blend to 50%; additional cases cover age weighting,
staleness/future timestamps, status, depth, market identity, duplicate venues,
and invalid configuration. Full local gate: 287 tests pass; 90.46% aggregate
statement/branch coverage; Ruff, strict mypy (44 files), secret scan,
config/mapping diagnostics, and deterministic foundation replay pass.

## MICRO-FINANCE-02 — Uncertainty, executable edge, and complete-set scan

Date: 2026-09-29. Status: COMPLETE (diagnostic research functions only).

Extended the reference estimates with a documented max-of-penalties
uncertainty estimate: weighted reference spread, source disagreement, normalized
staleness, explicit mapping penalty, and floor/cap. YES and NO executable edges
use the Susquehanna ask and its exact binary complement, explicit per-contract
cost, and uncertainty aversion. Evaluation requires fresh healthy target data,
matching market identity and evaluation time across reference/uncertainty/target,
and explicitly suppresses both sides unless the caller supplies a mapping
approval flag. That flag is not connected to or a substitute for live mapping
approval. A complete-set assessment computes guaranteed payout less both leg
costs for caller-verified complementary contracts; it emits no order or sizing.

Tests include hand-calculated uncertainty/edge examples, source disagreement and
age penalties, strict threshold behavior, mapped-market and freshness failure
cases, complement properties, invalid numeric/configuration inputs, and
complete-set payoff/cost scenarios. Full local gate: 306 tests pass; 91.71%
aggregate statement/branch coverage; Ruff, strict mypy (46 files), secret scan,
config/mapping diagnostics, and deterministic foundation replay pass. No live
data, strategy selection, risk sizing, or execution is included.

## 2026-09-30 — MICRO-RISK-01 review corrections

Status: PASS locally. Require immutable tuples for contract exposures and binding
limits. Reject lists and one-shot iterators before traversal so input validation
cannot discard exposure or allow caller mutation of frozen snapshots. Accept all
37 digits needed by the existing 19-integer/18-fractional-place amount range;
valid additions no longer fail decision construction. Use a dedicated Decimal
context so caller exponent limits and traps cannot change risk calculations.

Changed: risk engine, unit/property tests, implementation status, and decision log.
Regression checks cover both reported defects, result carry beyond the contract
cap, mutable decision limits, and hostile ambient Decimal settings. A generated
property compares approval and exact balances against integer arithmetic across
the supported quantity and amount ranges.

Verification: `.venv/bin/python scripts/check.py` PASS (494 tests; strict mypy on
54 files; formatting, lint, secret scan, configuration/mapping diagnostics, and
foundation-v1 replay); risk statement and branch coverage 100%.
`.bootstrap-venv/bin/uv build --offline --no-build-isolation --cache-dir .uv-cache`
and `.venv/bin/python scripts/wheel_smoke.py --uv .bootstrap-venv/bin/uv` PASS.
Wheel replay matches the saved baseline and rejects live mode. No remote CI run
for these changes. Review scope excludes the earlier unpushed Alpha commit.
Portfolio controls, durable reservations, and submission remain unimplemented.

## 2026-10-01 — MICRO-REVIEW-02: specification-based finance and fill review

Status: PASS WITH LIMITATIONS locally; MACRO-FINANCE-01 personal review pending.
Reviewed all staged code, tests, baseline, and records against sections 4, 8, 10,
12–17, and 20 of PROJECT_SPEC. Corrected omitted cost reserves, absent Kelly cap
and common opportunity record, missing account freshness/reconciliation gating,
ambiguous stream selection, taker disagreement bypass, opposite-side persistence,
Decimal precision failures, fill market/time binding, zero-share crossing maker
results, and inconsistent fill cost/status records. D026/D027 identifiers now avoid
the existing D025 collision. Detailed requirement-to-test mapping is in
`docs/review-macro-finance-01.md`; assumptions and scope are recorded in D028.

Changed: finance decision pipeline, fill simulation, cost-aware risk records,
signal-aware timing, semantic unit/property/integration tests, finance-v2 baseline,
and checkpoint/review/status records. Finance-v1 is retained unchanged as history;
v2 reserves ten times the 0.01 cost allowance and expects 5.10 maximum loss.

Verification: `.venv/bin/python scripts/check.py` PASS (584 tests, 97.51% coverage;
Ruff format/lint, strict mypy on 67 files, secret scan, configuration/mapping checks,
and foundation replay). Financial replay also passes source-order and process-
restart checks; fill property tests compare quantities/cost against integer math.
`.bootstrap-venv/bin/uv build --offline --no-build-isolation --cache-dir .uv-cache`
and `.venv/bin/python scripts/wheel_smoke.py --uv .bootstrap-venv/bin/uv` PASS.
Strict hash-verified pip-audit: no known vulnerabilities. No remote result is
claimed by these local checks.

No network venue operation, credential use, or trading authority was introduced.
Account/mapping/scenario assertions need authoritative integration; simulation
is a one-event purchase-cost model, without durable idempotent accounting or
fee posting. Next: independent state-machine/fill-accounting tests behind the
existing live gates, while the user reviews finance assumptions.

## 2026-10-01 — MICRO-EXEC-01: order state machine

Status: PASS LOCALLY. Added the pure reducer in `src/susqali/execution/orders.py`
for risk approval, submission, acknowledgement, partial/full fills, cancel
request/race, rejection, expiry, submission/cancel timeout, and reconciliation.
Timeouts enter `UNKNOWN`; neither retry nor an absent lookup result creates a
replacement order. Conflicting state enters `RECONCILIATION_REQUIRED`, and only
a matching venue snapshot can resolve it. Quantity/status/venue-ID invariants
are checked at construction and transition boundaries. A parameterized test
matrix exercises every status/event pair; constructor, fill-overrun, timeout,
and reconciliation failure paths are covered. The order module has 100%
measured statement and branch coverage.

Verification: `.venv/bin/python scripts/check.py` PASS; 766 tests, 97.62%
branch-aware aggregate coverage (95% floor), strict mypy on 70 source files,
Ruff format/lint, secret scan, configuration/mapping diagnostics, and saved
foundation replay pass. No order transport, persistence, credentials, or venue
calls were added. No remote CI ran. Next: MICRO-EXEC-02 fake-server request
generation, after verifying current official API documentation; live order
submission remains gated.

## 2026-10-01 — MICRO-EXEC-02: Susquehanna request preparation

Status: PASS WITH LIMITATIONS LOCALLY. Verified the current official API
Reference and guide, then added pure wire-ready builders in
`src/susqali/execution/susq_orders.py` for `POST /orders` and
`DELETE /orders/{id}`. They enforce participant order quantity limits, exact
0.005 limit ticks, UTC expiry, the documented body names, and numeric JSON
prices without binary floating point. Requests contain no authentication data
and are never sent by production code.

The test-only fake models identical idempotency-key/payload replay, changed
payload conflicts, a 502 `ORDER_STATUS_UNKNOWN` after simulated acceptance,
and the fill-vs-cancel race. Tests verify that an identical retry returns the
original order and never creates a second one, while cancellation conflict
requires order/fill reconciliation. This is a local fake contract test, not a
real API call or live/sandbox validation.

Verification: `.venv/bin/python scripts/check.py` PASS; 788 tests, 97.70%
branch-aware aggregate coverage, strict mypy on 73 source files, Ruff, secret
scan, config/mapping diagnostics, and foundation replay pass. The state reducer
and request builder each have 100% measured statement/branch coverage. No
remote CI ran. Next: MICRO-EXEC-03 account reconciliation across restart; all
credential and live-trading gates remain closed.

## 2026-10-01 — MICRO-REVIEW-03: staged execution behavior review

Status: PASS WITH LIMITATIONS LOCALLY. Reviewed all staged execution code,
tests, and records against PROJECT_SPEC sections 12.8, 12.9, and the execution
checkpoints. Fixed loss of pending cancellation on partial fills, duplicate
fill counting, and reconciliation that could erase previously observed fills.
Fill events now require stable identities; immutable complete fill ledgers
reconcile cumulative quantities and survive duplicate delivery after closure
or reconciliation. Terminal discrepancies can enter reconciliation but cannot
silently reopen a confirmed terminal order. Invalid snapshot enum strings and
fully filled cancelled/expired states fail closed.

The transition matrix now defines expectations independently of the production
table. Added behavioral regressions for cancellation races, duplicate and
conflicting fills, monotonic reconciliation, immutable evidence, and terminal
uncertainty. Fake-server scenarios now query authoritative state before an
uncertain retry, as required by section 12.8. Its responses are explicitly a
behavior model, not a full response-schema fixture.

Rechecked public https://sig.thesuper.market/api/v1/docs (embedded OpenAPI)
and https://sig.thesuper.market/docs/markets-and-trading for order quantity,
ticks, expiry, idempotency, and cancellation semantics. No order endpoint was
called. No request-builder contract discrepancy was found.

Verification: `.venv/bin/python scripts/check.py` PASS: 799 tests, 97.53%
branch-aware coverage, Ruff format/lint, strict mypy on 73 files, secret scan,
configuration/mapping diagnostics, and saved replay. Offline source/wheel build
and `scripts/wheel_smoke.py` PASS, including fresh-install deterministic replay
and rejection of live mode. Strict hash-verified `pip-audit` PASS with no known
vulnerabilities. Remote CI has not run for this commit.

Limitations: this remains pure offline lifecycle/request preparation. Snapshot
authority, freshness, stable venue fill IDs, and complete fill history are caller
obligations. Persistent deduplication, response parsing, account recovery,
network transport, and execution authorization remain future work; this does
not complete MICRO-EXEC-03 or authorize live trading.

## 2026-10-01 — MICRO-REVIEW-04: storage and simulation semantic review

Status: PASS WITH LIMITATIONS for the reviewed primitives. Reviewed the staged
snapshot store and single-step simulation against PROJECT_SPEC 12, 13, 14, 15,
and the execution/simulation milestones. MACRO-SIM-01 remains incomplete: the
single synthetic step does not prove recorded multi-step operation, net P&L,
or the required performance and full failure/recovery matrix.

Fixed: existing portfolios could disappear from simulation output; the prototype
now explicitly requires a flat unencumbered starting account. Simulation uses the
project's isolated Decimal context, and reports `gross_scenario_pnl` explicitly
because fees/allowances are not posted. YES and NO holdings are distinct position
keys. Snapshot positions, orders, and fills normalize deterministically; replayed
fill ordering no longer causes false reconciliation/idempotency conflicts.
Older reconciliation evidence and equal-time conflicting writes are rejected.
Position values require Decimal types; persisted fractional JSON numbers are
rejected instead of being converted from binary float. Ephemeral SQLite paths
are rejected because per-operation connections cannot preserve them. SQLite WAL,
shared-memory, and rollback-journal files are ignored as private runtime data.

Validation in an isolated copy of the reviewed files (excluding unrelated
attribution work): `scripts/check.py` PASS, 822 tests, 96.79% branch-aware aggregate
coverage, strict mypy on 79 files, Ruff format/lint, secret scan, config/mapping
audits, and saved replay. Added stale/conflicting evidence, side identity,
reordered fills, malformed checksummed payload, injected write failure,
post-restart duplicate fill, nonempty portfolio rejection, rejected decision,
and ambient Decimal precision regressions. Offline source/wheel build and
fresh-install `scripts/wheel_smoke.py` PASS. Dependencies are unchanged; the
previous dependency audit was not rerun. Remote CI is not yet verified.

Remaining boundaries: snapshot comparison does not authenticate the source or
prove wall-clock freshness; callers must validate both. No venue account parser,
network transport, backups/restore workflow, or sustained simulated bot is added.
Next: recorded multi-step accounting and complete MACRO-SIM-01 evidence.

## 2026-10-01 — MACRO-SIM-01: recorded taker simulation

Status: PASS WITH LIMITATIONS; PERSONAL REVIEW PENDING. Latest merged changes
are incorporated at a72f129. Recorded canonical events now drive the financial
pipeline, risk checks, simulated order lifecycle, fills, durable account evidence,
and net settlement P&L. Cash is not recycled between decisions: unsettled holdings
remain exposed until an explicit settlement event. Actual entry fees are posted,
settlement fees are reserved, and the configured fee model cannot exceed the
decision's cost allowance. Repeated evaluations cannot reuse consumed quote depth.

Determinism/lineage: immutable recording and policy hashes, stable simulated order
IDs, complete per-event account snapshots, decision reasons, and saved
`tests/baselines/bot-recording-v1.json`. The synthetic fixture buys 30 shares at
0.50, posts 0.09 entry fees and reserves/posts 0.03 settlement fees; YES settlement
returns net P&L 14.88, NO settlement returns -15.12. Marked drawdown is 3.12 in the
YES baseline. Unsettled runs report no final realized P&L. Drawdown samples only
usable executable-side marks; unavailable intervals are not inferred.

Verification: full `scripts/check.py` PASS: 841 tests, 95.70% branch-aware aggregate
coverage (95% floor), strict mypy on 84 files, Ruff, secret scan, offline adapter
contract suite, mapping/config diagnostics and saved foundation/finance/bot
baselines. Includes holdings/exposure and depleted-depth gates, malformed or
conflicting recordings, sequence gaps, disconnect/recovery snapshots, partial and
missed fills after injected depth loss, repeated-event deduplication, contradictory
settlement, isolated Decimal context, interrupted snapshot batches, and separate
process prefix/full recovery. Existing order-UNKNOWN and timeout-after-acceptance
fake-server tests still pass; no real order transport was exercised.

Performance: `python -m scripts.profile_bot_replay` reproduced 1,000 unique events
(three orders followed by settled no-ops): 0.291 s traced replay, 2,352,078 bytes
peak Python-traced allocation, 0.874 s snapshot persistence, 1,150,976 bytes SQLite
storage. Host-specific observations, not SLOs or a busy-market soak. Inputs are
bounded to 10,000 events / 5 MB JSONL; snapshots retain cumulative order history
and can grow faster with trading activity. No network calls or rate-limit load.

Offline source/wheel build PASS through installed uv-build; importing the new
simulation modules and loading the recording directly from the built wheel PASS.
Fresh-environment wheel smoke was not rerun (uv frontend unavailable in shell).
Dependencies unchanged; previous audit not rerun. Remote CI not verified.

Personal review order: `simulation/runner.py` (cash, fee reserve, portfolio rebuild,
depth consumption, settlement); `simulation/recorded.py` (strict schema and event
identity); `simulation/bot.py` (cost model); `tests/replay/test_bot_recording.py` and
the new baseline. Questions: are the fee/reserve accounting and explicit settlement
semantics acceptable? Are the deliberately limited simulation assumptions clear?

Limitations: synthetic canonical recording, not captured live venue traffic;
caller-supplied mapping/scenario proof and typed policy rather than application
TOML integration; no credentials, venue transport, or live order creation. Replay
starts flat and recovery recomputes from the immutable beginning; it does not
resume a live worker from an account-only checkpoint. Taker fills use one recorded
top-of-book; partial/missed paths are fault-injected. Maker decisions safely wait
because recording-backed resting flow is not integrated. This milestone is the
offline taker integration, not MACRO-EXEC-01 or live/shadow readiness.

Staging scope: simulation code, fixtures/baseline, tests, profile script, and status
records. Independent attribution work remains unstaged and accounted for in the
working-tree test total. Continue MICRO-LEARN-01 while review is pending; model
promotion, live orders, credentials, cloud resources and deployment remain blocked.

## 2026-10-01 — MICRO-REVIEW-05: recorded replay behavior review

Status: PASS WITH LIMITATIONS; MACRO-SIM-01 personal review remains pending.
Reviewed all staged simulation code, recordings, baselines, profiling, and status
records against the project specification. Fixed three behavioral defects:
configuration identity omitted the kill switch; repeated evaluations of unchanged
quotes counted as distinct persistence evidence; and outage/stale-account skips
could retain a qualifying timing streak. Timing observation IDs now identify
recorded market state. Missing/stale evidence and disconnect/sequence failures
break persistence while preserving the last-intent debounce clock. Fee parameters
and initial replay cash are bounded before exact arithmetic.

Regression tests cover configuration identity, repeated-quote persistence,
outage recovery, stale evidence while flat, debounce preservation, unbounded
fees, and NO-side complement pricing with both settlement outcomes. The corrected
baseline has two 10-share YES purchases: 0.06 entry fees, 0.02 settlement fees,
net winning P&L 9.92, losing P&L -10.08, and maximum marked drawdown 2.08.
Baseline configuration/result hashes changed accordingly; the recording is
unchanged. These results supersede the pre-review three-purchase figures above.

Isolated validation excludes independent untracked attribution/measurement work:
`scripts/check.py` PASS, 846 tests, 95.94% branch-aware coverage, strict mypy on
83 files, Ruff format/lint, secret scan, config/mapping diagnostics, and saved
replay baselines. Offline source/wheel build and fresh-environment wheel smoke
PASS. Dependencies unchanged; previous dependency audit not rerun. Remote CI
has not been verified for this commit.

Repeated 1,000-event local profile: two orders plus settled no-ops, 0.282 s replay,
2,215,260 peak Python-traced bytes, 0.905 s persistence, 946,176 SQLite bytes.
These are host-specific measurements, not busy-market capacity or live SLOs.

Personal review: inspect `simulation/runner.py` timing evidence and fee reserves,
then `simulation/bot.py` cost assumptions, then the replay regressions/baseline.
Please assess whether explicit synthetic fees and settlement assumptions are
suitable for the next research phase. All previously recorded live-execution,
model-promotion, credential, and cloud gates remain closed. Safe independent
attribution research may continue while this review is pending.

## 2026-10-01 — MICRO-LEARN-01 through MICRO-LEARN-04

Status: PASS WITH LIMITATIONS, offline recorded research.

- LEARN-01: detector/version attribution, fill rate, expected/realized net P&L,
  fee decomposition, Brier/log loss, calibration buckets and timed executable-side
  markouts. Missing marks and unsettled outcomes remain explicit. Actual replay
  decision traces supply probability and edge. Duplicate terminal order results
  fail closed; this is not the live incremental-fill ledger.
- LEARN-02: exact receipt-time lead-lag pairs, Decimal correlation, chronological
  train/evaluation split, purged crossing labels, embargo and enforced sample and
  overlapping-window warnings. No fitting on evaluation, interpolation, causal
  claim, or statistically validated confidence estimate.
- LEARN-03: versioned, ranked reference-value review proposals with mechanism,
  falsification test, observed capacity, failure modes and retained terminal
  rejection reasons. Capacity is per dataset; confidence is a capped heuristic.
  This narrow miner is not discovery across every strategy family.
- LEARN-04: frozen immutable champion/challenger models replay identical data
  under shared costs and risk policy in isolated accounts. Decision/P&L differences
  cannot promote a model. Drawdown comparison is unavailable across missing marks.

## 2026-10-01 — MACRO-LEARN-01: recorded research loop

Status: PASS WITH LIMITATIONS; PERSONAL REVIEW PENDING. Base ca059e6 incorporates
the user's latest merge. Recorded decisions become versioned research summaries,
replayable challengers and falsifiable proposals without affecting production.
The loop is explicitly invoked offline, not an unattended live learning daemon.

Verification: `scripts/check.py` PASS, 939 tests, 96.05% branch-aware aggregate
coverage against the 95% floor, strict mypy on 96 files, Ruff format/lint, secret
scan, offline adapter contracts, config/mapping diagnostics and saved replay
baselines. Offline source/wheel build and fresh-environment installed-wheel smoke
PASS. Strict hash-verified dependency audit passed with no known vulnerabilities;
dependencies unchanged. Merged PR #10 CI passed; this new work is not pushed and
has no remote CI result. No API contracts or tournament assumptions changed.

Cross-boundary evidence: replay cash/fees/settlement reconcile exactly with net
attribution; SHA-addressed artifacts round-trip across a separate process;
identical publication is idempotent; corruption, symlinks, interrupted publication
and post-publication directory-fsync faults fail safely. Existing simulation
restart, uncertain-order, partial/missed-fill and sequence-gap suites still pass.
Additional regressions reject duplicate terminal order attribution and insufficient
aggregate YES/NO liquidation depth. Decimal context independence remains tested.

Saved research baseline: two 10-share fills, expected net P&L 3.92, realized net
P&L 9.92 on the synthetic winning outcome. Six usable quote samples; all ten
requested timed marks are unavailable in this deliberately sparse recording.
Separate markout tests cover measured executable YES/NO prices, fees, depth and
time windows. Calibration counts predictions, not independent market outcomes.
Per-fill horizon marks remain separate from detector-level attribution summaries.
Replay trace/config identity advances to bot-replay-v2; recorded input is unchanged.
Three unavailable equity marks are exposed; marked drawdown 2.08 is not a complete
drawdown bound and comparison correctly reports no drawdown difference.

Resource review: 1,000 synthetic events (two fills then settled no-ops) took
0.332 s traced research replay, 5,005,654 peak Python-traced bytes, 0.034 s artifact
publication and 5,206 artifact bytes. Bot replay took 0.283 s, 2,220,636 peak
traced bytes, 0.902 s persistence and 946,176 SQLite bytes. These host-specific
measurements are not busy-market capacity or SLOs. Input/summary size bounds remain
enforced; markout joins can grow quadratically, and account snapshots retain
cumulative order history. No network traffic or rate-limit load was introduced.

Personal review order: `research/replay.py` (actual decision lineage and accounting),
`measurements.py` (side, fees, terminal identity and executable marks),
`temporal.py` (split/purge/embargo), `challengers.py` (freeze and shared risk),
`artifacts.py` (atomic immutable summaries), `mining.py` (heuristic research-only
proposals), then the integration tests and research baseline. Please assess:
are the attribution/measurement conventions acceptable; are temporal leakage and
missing-data limitations explicit enough; is the no-promotion boundary clear?

Limits: synthetic canonical data, caller-asserted training provenance and
mapping/scenario proof, no real out-of-sample profitability evidence, no calibrated
production model, no live transport, and no application TOML/CLI policy integration.
Artifacts deliberately omit raw account snapshots. All order, promotion, credential
and cloud gates stay closed. Staged locally for external QA, not committed/pushed.
Continue safe application integration while personal review remains pending.

## 2026-10-01 — MICRO-REVIEW-06: recorded research semantic review

Status: PASS WITH LIMITATIONS; MACRO-LEARN-01 personal review remains pending.
Reviewed all staged attribution, temporal research, challenger, mining, artifact,
replay-depth, profiling, and package changes against the project specification.
Fixed research measurements that could backdate a delayed quote to its wire
receipt time before replay availability. Markouts and lead-lag samples now use
the recorded event availability time, never earlier than receipt; the artifact
explicitly records this convention. The research baseline digest changes for
that added policy field; its P&L, fills, and source recording are unchanged.

Challengers must now share the per-contract cost reservation as part of their
risk policy. Mined hypothesis versions bind the minimum-sample policy as well
as dataset identity, preventing a changed confidence/sample threshold from being
silently discarded as an existing version. Artifact directory-creation failures
are reported through the store's error boundary without modifying existing files.
Added regressions for all four fixes.

Validation used an isolated copy of the staged scope plus review fixes, excluding
concurrent unstaged CLI/configuration work. `scripts/check.py` PASS: 943 tests,
96.05% branch-aware aggregate coverage, strict mypy on 96 files, Ruff format/lint,
secret scan, config/mapping diagnostics, offline contracts, and saved replays.
Offline source/wheel build and fresh-install wheel smoke PASS, including imports
of the new research modules, deterministic replay and live-mode rejection.
Dependencies are unchanged; the previous audit was not rerun during this review.
Remote CI has not been verified for the new commit.

Repeated 1,000-event synthetic research profile: 0.337 s replay, 5,005,654 peak
Python-traced bytes, 0.033 s artifact publication, 5,284 artifact bytes. This is
a two-fill/no-op-heavy fixture, not a production capacity measurement.

Personal review should focus on `research/replay.py` availability timestamps,
`challengers.py` shared risk assumptions, and `mining.py` version identity before
their regression tests. Please assess the availability-time convention and the
heuristic proposal confidence policy. Sparse synthetic evidence, caller-asserted
training provenance, missing horizons/equity marks, and no automatic promotion
remain explicit limitations. Safe offline application integration may continue;
live orders, model promotion, credentials and cloud/deployment gates stay closed.

## 2026-10-01 — MICRO-APP-01: public offline research configuration

Status: PASS WITH LIMITATIONS. Added `config/research.toml`, immutable typed
configuration, explicit public summary/hash and a configured application replay
bridge. Bounded strict TOML rejects unknown/credential fields, unquoted or invalid
financial values, environment interpolation, malformed windows and bad encoding.
Synthetic cash/cost inputs are not actual account state or official venue fees.
The original application's zero exposure caps and live/canary rejection are
unchanged. Shadow/halted modes cannot invoke the new recorded-research bridge.

`check-research-config` now validates offline inputs through the common local/CI
gate. `inspect-research` verifies checksum and research-only envelope without
printing arbitrary fields, fitting models, promoting, writing files or contacting
venues. Configured replay matches the reviewed research baseline exactly.
General frozen-model deserialization/CLI replay and production strategy parameter
configuration remain incomplete; callers supply an already validated typed model.

Verification: full working tree `scripts/check.py` PASS, 971 tests, 96.10% branch-aware
coverage, strict mypy on 100 files, Ruff, secret scan, offline contracts and saved
baselines. All 28 new configuration/application test cases pass, including poisoned
artifact fields and redacted failures. Offline build and fresh-wheel smoke PASS,
including installed CLI research-policy validation. Dependencies unchanged; no
network, authentication, resource creation or order transport introduced.

Recorded research macro has been independently reviewed; personal review and
safety-critical gates remain pending. Continue with the AWS bootstrap prerequisite
and remaining offline integration; this supplemental micro is not a new macro or
deployment/shadow readiness claim.

## 2026-10-01 — MICRO-AWS-00: bootstrap in progress

Status: IN PROGRESS, not a completed checkpoint. Current official setup instructions
were read in full. macOS detected; curl and uv 0.12.20 verified; official CLI host
connectivity verified. Downloaded and inspected AWS's complete shell installer,
then installed AWS CLI 2.37.7 locally after approval; installer verified the macOS
package signing identity. Profile `Susqali` uses project/deployment Region
`us-east-2`. Browser login completed and the read-only STS identity check succeeded;
account identifiers and credential material were not printed or recorded.

Next user-participated step is the Agent Toolkit wizard, using its required
`us-east-1` service Region. MCP profile binding, catalog verification and appropriate
AWS experience rules remain pending; existing instructions must be preserved.
No cloud resources, deployment, public service or live orders were created.
Whole-system live-data readiness remains unproven: actual venue transport,
authenticated read-only setup and sustained capture/replay-consistent shadow
testing are still required. Offline validation is not a substitute for that run.

## 2026-10-01 — MICRO-AWS-00: bootstrap verification

Status: PASS WITH LIMITATIONS. User supplied the official Toolkit setup command;
execution completed successfully for Codex only. Installed 24 default AWS skills
globally; remote catalog verification returned 114 available skills. Added only
`AWS_MCP_PROXY_PROFILES=Susqali` to the generated AWS MCP configuration, preserving
its command/arguments and other server entries. Installed the already verified
uv/uvx 0.12.20 binaries into the local tools directory after approval so the
generated `uvx` launcher resolves. Added the complete official new-experience rules
to root AGENTS.md under stable markers without deleting project instructions.

Profile is `Susqali`; selected Region is `us-east-2`; Toolkit setup/catalog use
`us-east-1` as required. Identity, installed CLI, catalog and local profile binding
checks passed. No credentials, account identifiers or configuration caches enter
the repository. No paid resources, deployment, public services or orders created.

Required next action: end this setup session and start a new Codex session to load
the newly installed skills, rules and MCP connection. Actual runtime MCP use has
not been verified here. Confirm assigned project Region in AWS Settings and plan
status before any deployment; a locally selected Region alone is not proof of
the project's allowed Region. AWS guidance preference has been asked separately.
Live-data transports and whole-system shadow testing remain required; completing
this bootstrap does not satisfy MACRO-AWS-01 or MACRO-SHADOW-01.


## 2026-10-01 — MACRO-LEARN-01 delegated checkpoint review

At the user's explicit request, Codex performed the pending review of commit
0d38080 on the user's behalf. Status: REVIEWED_ACCEPTED_WITH_LIMITATIONS_BY_DELEGATION.
No additional blocking defect was found in the offline research scope.

Reviewed measurement availability and fee accounting, proposal confidence and
version identity, frozen challenger boundaries, missing-data reporting, and
promotion controls. Availability-time joins are conservative and cannot backdate
quotes. Proposal confidence is a capped ranking heuristic, not a probability of
profit or statistical confidence; observation counts are not independent market
samples. Synthetic results and incomplete markouts cannot establish profitability.
Challengers share cost reservations and risk policy; no replay/miner path promotes
a model or grants execution authority.

Verification: 119 focused integration, measurement, temporal, challenger, and
hypothesis-governance tests PASS in the isolated committed-code copy. The prior
943-test full suite, build and wheel smoke remain the full validation baseline.
No code changed during this delegated review. Concurrent application changes
were excluded. MACRO-LEARN-01's review is complete by explicit delegation, not
represented as a personal inspection by the user. Other pending checkpoints
and all live-order, canary/promotion, credential, cloud and deployment gates are
unchanged. Continue safe offline application integration.

## 2026-10-01 — MICRO-DATA-05 / MICRO-SHADOW-01: read-only live boundary and blocked shadow smoke

Status: PASS WITH LIMITATIONS (MICRO only). Resumed at the user's request;
no infrastructure deployment or live orders authorized. Existing working-tree
application changes were preserved. Checked local filenames: `.env.example`
exists, no `.env`; no secret file contents were read.

Changed: `adapters/public_http.py`, `adapters/susq/http.py`,
`operations/secrets.py`, `adapters/polymarket/discovery.py`,
`adapters/susq/readonly.py`, `adapters/normalize.py`, `app/public_probe.py`,
`app/shadow.py`, CLI, and associated contract/unit/integration tests.
The public transport allows only explicit discovery/book GET routes, bounds
responses/timeouts/retries, rejects redirects and omits HTTP error bodies.
The authenticated transport permits only scoped tournament markets/detail/positions
GETs. The user identified an existing Secrets Manager secret and JSON field;
retrieval uses profile Susqali and selected Region us-east-2, with CLI stdout
captured in memory, hidden credential repr, no values in argv or exception output.

Current official Susquehanna API docs were fetched and their embedded OpenAPI
inspected. BookVersion now documents `asOf.sequence` (last engine event) and
`asOf.at` (engine capture clock); null means an unversioned database read.
The live detail adds `thumbnailUrl`. The parser accepts/validates these additions;
only open engine-versioned observations can be healthy, and future/stale timestamps
still fail the canonical freshness check. REST versions are not contiguous stream
sequence cursors. Legacy fixtures/database reads remain degraded. Gamma's documented
encoded outcome labels are now supported, with reversed labels mapped correctly
and nonbinary/ambiguous labels rejected.

Actual authorized read-only evidence: Susquehanna market 318 returned HTTP 200,
exact expected ID/title matched, versioned YES book normalized fresh; tournament
positions returned HTTP 200 and passed existing parsing (values not printed/saved).
A bounded three-poll run produced three fresh target samples, three
`mapping_unapproved` rejections, zero fills and zero orders; immediate replay of the
same in-memory inputs matched exactly. Result SHA256:
`52bb4b7509621390c7d64db9ba26f2c0a69d35e7acb6558ad8d1a6c14888b0fa`.
Validation deliberately used a synthetic test policy/cash, with mapping authority
hard disabled; it does not assert actual account reconciliation or profitability.

Polymarket Gamma market 1280801 returned 200 through an initial curl read and
confirmed encoded `outcomes`. Both reference metadata reads through the Python
transport returned 403; Kalshi curl also returned 403. No access restrictions
were bypassed. Reference books, streaming recovery and a sustained three-venue
shadow run remain unverified. No mapping was approved or mutated.

Verification: `.venv/bin/python scripts/check.py` PASS — 1,034 tests,
95.73% branch-aware coverage, strict mypy on 109 files, Ruff formatting/lint,
secret scan, registry audit and unchanged saved replay baselines. Tests include
bounded transient/permanent retry behavior, route/redirect restrictions, secret
failure redaction, engine timestamp validation, database degradation, outcome
orientation, whole-system blocked shadow replay and unchanged simulated balances.
`uv build --offline` PASS. Fresh installed-wheel smoke is recorded below.

Not MACRO-SHADOW-01: no sustained healthy reference feeds, approved rule checksums,
real account-to-simulator reconciliation, complete live recorder/restart worker,
or whole-system live hypothetical fill assessment. Pending MACRO reviews remain
pending. Next: diagnose documented public reference connectivity, add complete
metadata/rule refresh and durable live capture, then sustained shadow/replay tests.

Fresh installed-wheel verification: `.venv/bin/python scripts/wheel_smoke.py
--uv /Users/alikalbouneh/.local/bin/uv` PASS — isolated install, repeated-process
saved replay baseline, research config validation and live-mode rejection.
Final `git diff --check` and secret scan PASS. No dependencies changed. Existing
pending reviews remain unchanged; no new MACRO capability is claimed complete.


## 2026-10-01 — MICRO-DATA-06: authenticated bounded market WebSockets

Status: PASS WITH LIMITATIONS (MICRO only). User authorized using the existing
Kalshi/Susquehanna Secrets Manager fields and pushing a tested checkpoint PR.
No infrastructure deployment or live orders authorized.

Changed: shared streaming transport, Kalshi signing/stream driver, Susquehanna
realtime token/private market driver and revision fold, named secret loader,
probe-streams CLI, source-time normalization, locked runtime dependencies, wheel
smoke and auth/contract/state/driver/application tests. Preserved prior local
research/application integration and included it in this checkpoint.

The transport rejects redirects, bounds JSON frames/queues/retries/duration,
uses fixed redacted errors, and disables websocket wire logging. Kalshi signs
only the market-data handshake path, resets synchronization on reconnect, and
rejects gaps. Susquehanna mints scoped realtime tokens through the documented
POST, joins only the private tournament market topic, handles version ordering,
revision gaps, compact resync, null trade sequence, settlement, expiry and
heartbeat acknowledgement; REST snapshots bootstrap/recover state and refresh
every five seconds. Secrets/private keys/token responses remain in memory.

Live evidence: 35 seconds on AL-02 Democratic, one connection/subscription per
venue, zero failures. Kalshi snapshot count 1, pushed updates 0; its absent source
timestamp keeps the observation degraded. Susquehanna healthy REST snapshots 7,
pushed updates 0; private channel join and heartbeat succeeded. Both sockets
closed at completion. No user order/fill channel, orders or deployment.

Fixed defects: idle initialized Kalshi book caused needless reconnect; quiet
books now remain subscribed without becoming fresh by receipt alone. Missing
Kalshi source time degrades instead of rejecting an otherwise valid snapshot.
Reconnect quote IDs carry a session namespace. Invalid PEM now returns the
CLI's redacted failure. Fresh-wheel runtime installation uses hash-verified
locked dependencies downloaded into the temporary environment; the first
offline-cache attempt failed because cffi was unavailable from that cache.

Verification: full shared gate PASS, 1,098 tests, 95.67% branch-aware coverage,
strict mypy on 120 files, Ruff, secret scan, mapping audit and unchanged saved
replay baselines. Strict hash-verified dependency audit: no known vulnerabilities.
Final sdist/wheel build PASS; fresh installed-wheel verification recorded below.
Tests exercise signatures, private topic scope, redirects, malformed frames,
subscription errors, heartbeat, reconnect, gaps, expiry, duplicate revisions,
REST/version ordering, redaction and disabled order authority.

Limitations: no actual pushed market update observed during the quiet pilot;
stream update behavior is covered by synthetic fault injection. No Polymarket
live streaming, durable live recorder, multi-market worker, real account
reconciliation or sustained whole-system shadow readiness. Registry approvals
remain zero. Not a new MACRO checkpoint; existing personal reviews stay pending.
Next: Polymarket/coverage, fresh metadata/rules, durable recording/recovery and
sustained shadow/replay comparison.

Final rebuilt-wheel verification PASS: isolated installation, repeated-process
foundation-v1 replay digest, public/research config validation and live rejection.
`git diff --check` PASS. Remote checkpoint CI will be checked after push.


## 2026-10-01 — MICRO-DATA-07: public Polymarket and three-venue bounded pilot

Status: PASS WITH LIMITATIONS (MICRO only). Continued from merged PR #12,
base ca2b48f. No orders, infrastructure or user-account Polymarket access.

Changed: raw Polymarket book-event support; bounded public stream driver; fresh
AL-02 Gamma identity/outcome/open-state gate; public-only CLI command; third
feed in probe-streams; identified HTTP client; driver/application fault tests.
Official realtime docs distinguish SDK envelopes from raw event_type frames and
document market subscribe, PING/PONG and dynamic token subscriptions.

Python's default User-Agent returned 403 for Gamma. An honest
Susqali/0.1 (read-only research) User-Agent returned 200 for the same official
URL; adopted it without proxy changes, browser impersonation or authentication.
Public metadata and CLOB REST book now parse successfully; Kalshi public REST
metadata still returns 403. Fresh metadata must match market ID/title and explicit
binary labels, active/open/orderbook state. Token orientation follows labels.

Live messages showed price_changes contains both verified YES/NO tokens.
Known sibling-only changes do not refresh the YES book; unknown tokens/conditions
fail closed. Relevant changes reconnect for a full snapshot, without guessing
incremental size semantics. Resyncs are distinct from connection failures, with
one-second spacing, 30 connections and three-fault budgets. Strict raw-array
framing, exact decimal strings, duplicate-key rejection, initial timeout,
heartbeat acknowledgements, timestamp regression/conflict and metadata changes
are tested. Tick/settlement changes stop for metadata refresh.

Actual 35-second three-venue pilot: Kalshi one snapshot and six live deltas;
Susquehanna seven REST refreshes, no pushed updates; Polymarket eight full
snapshots/eight resyncs; zero connection failures. Later optional feature
broadcasts produced an unknown condition and were rejected; optional features
were removed from the subscription. Final standard public-only 25-second pilot:
three snapshots, two planned resyncs, zero failures, null final fault. All sockets
closed at completion. No mapping approvals, account reconciliation or shadow
readiness claim.

Full shared gate PASS: 1,133 tests, 95.82% branch-aware coverage, strict mypy
on 123 files, Ruff, secret scan, mapping audit and saved replay baselines.
Fault tests include unknown sibling/condition, malformed/oversized arrays,
heartbeat timeout, missing initial snapshot, duplicate/conflicting/regressing
books, metadata mutation, recovery budget and CLI redaction. Final build PASS;
fresh installed-wheel result recorded below. Dependencies/lockfile unchanged
from the previous strict audited checkpoint.

Limitations: snapshot-only recovery introduces churn and gaps; it is not a
sustained incremental depth service. No durable raw/normalized live recorder,
restart worker, full registry metadata/rule refresh, actual account reconciliation
or whole-system shadow run. Synthetic financial/replay baselines remain unchanged.
Not a MACRO completion; prior user reviews/safety gates remain pending.
Next: durable live capture/replay, verified incremental recovery semantics,
mapping refresh, account reconciliation and sustained shadow.

Final rebuilt-wheel smoke PASS: isolated install, repeated-process foundation-v1
replay baseline, config checks and live rejection. Secret scan/diff whitespace PASS.

## 2026-10-01 — durable capture/recovery and review-only AWS definitions

MICRO-DATA-08, MICRO-SHADOW-02, MICRO-EXEC-04 and MICRO-AWS-01:
**PASS WITH LIMITATIONS**. MACRO-DATA-02 integration boundary:
**PASS WITH LIMITATIONS / PENDING USER REVIEW**; guide
`docs/reviews/MACRO-DATA-02.md`. No deployment or orders.

Changed: isolated multi-market canonical journal capture, periodic real-clock
blocked evaluations, durable export/backup and exact replay comparison, bounded
compressed local archive/restore, private heartbeat and disk reserve; scoped
account/history and rule diagnostics; shared process-local tournament read budget;
review-only Region-bound CloudFormation and systemd supervision/runbook.

Full gate: 1,198 tests, 96.16% branch-aware coverage (95% floor), strict mypy on
144 files, Ruff, secret scan, all saved replay baselines and mapping audit PASS.
Final offline build, fresh installed-wheel smoke and pinned local cfn-lint PASS.
Failure evidence includes abrupt subprocess termination mid-transaction,
contention/corruption/tampering, archive traversal/oversize/duplicate/checksum,
low disk, source clock preservation, multi-market isolation and storage-fault
cancellation of every feed. Dependencies/lockfile unchanged from strict audit.

Live 15-minute single-market evidence: 1,062 events, 405 mapping-blocked decisions,
15 matching backup replays, zero connection failures, 164 Polymarket resnapshots.
Three-minute two-market: 470 events, 179 blocked decisions, three equal backup
replays, zero failures, 78 resnapshots. Both place zero orders. Current official
API/rules rechecked, including 100 reads/min standard budget and 60-second 429
cooldown. Two AL-02 identities match fresh metadata, but rules remain unapproved.

AWS session renewal required direct browser sign-in and succeeded. Final periodic
60-second capture: 110 events, 75 decisions, identical restored replay, two
Susquehanna connection failures and 13 Polymarket resnapshots. Account retry
initially failed network-unavailable. These are unresolved faults, not readiness.

Limitations: no sanitized original source-wire journal; no atomic real account
checkpoint/economic ledger proof; process-local limiter and four-contract cap;
full registry rule validation, configuration/model loader and sustained learning
remain incomplete. Canonical restart obtains fresh snapshots. Local heartbeat
is not a feed SLO. Linux unattended supervision, remote archive recovery and
clock/alerts need deployment approval and real acceptance tests. MACRO-SHADOW-01,
MICRO-AWS-02/03 and MACRO-AWS-01 are not complete. Prior personal reviews and all
safety gates remain pending. Next: source evidence, gap reduction, account proof,
rule equivalence and safe wider whole-system shadow testing.

Final account retry succeeded: enrolled member and active tournament, zero
orders/fills/positions; history checkpoint changed between reads. Account
reconciliation remains false. No private balances or identifiers recorded.

Code commit 38c112e pushed as draft PR #14. Both remote push/PR CI runs PASS,
including fresh installed-wheel smoke and strict hash-verified dependency audit.
Actual 110-event live journal compressed, restored into a fresh directory, chain
verified and blocked replay digest matched the original. Personal review prompt
issued for MACRO-DATA-02; safe independent verification continued while pending.

MACRO-DATA-02 personally reviewed and accepted with limitations by the user
on 2026-10-01. Deployment/order gates remain closed; prior ALPHA/FINANCE/SIM
reviews remain pending. Source-event boundary inspection confirmed original
wire recording requires separate privacy filtering and adapter replay validation.

The user personally reviewed and accepted MACRO-ALPHA-01, MACRO-FINANCE-01 and
MACRO-SIM-01 on 2026-10-01. Acceptance retains the documented limitations.
Remaining safe implementation and AWS shadow deployment authorized under D046.

## 2026-10-01 — MICRO-AWS-02: unattended shadow supervision

PASS WITH LIMITATIONS. User-authorized D046 deployment created `susqali-shadow`
in us-east-2 using the active paid project, existing VPC/subnet and exact existing
secret ARN. No inbound ports, human credentials or order authority. An immutable
799cc2e wheel release passed manifest checks and foundation replay on Linux.
Unprivileged capture and c98dbd6 maintenance run under systemd; typed shadow mode,
retained encrypted volume, remote checksum/chain/replay-export restore, redacted
CloudWatch health metrics and five missing-data-breaching alarms are operational.

Full shared gate: 1,209 tests PASS, 96.16% branch-aware coverage; Ruff, strict mypy,
secret scan, config/mapping/replay gates PASS. Pinned cfn-lint 1.57.1 and Guard
3.2.1/five pinned official rules PASS. Account-aware change sets had no validation
errors; monitoring/IAM updates replaced no instance or retained state.

Actual acceptance: forced SIGKILL restarted automatically (NRestarts=1), preserving
all 29 pre-crash committed events as an identical chain prefix (32 final events).
EC2 reboot preserved the prefix and XFS volume UUID, automatically restarted the
worker/timer and passed remote backup/restore again. Clock skew observed below
55 microseconds. CloudTrail confirmed delivered audit logs; a real heartbeat
alarm arrived through encrypted SNS into internal SQS. Health logs confirm
heartbeat/archive success while feeds remain unhealthy and orders unavailable.

Checksum gates rejected a malformed binary transfer and an extra-newline script
before activation. Initial maintenance failed closed due to an omitted explicit
mode override and incorrectly formed logging ARN; corrected code/config was fully
tested, committed and redeployed before acceptance. No secrets exposed.

MICRO-AWS-03 remains incomplete because original sanitized source recording and
its durable retention are missing. MACRO-AWS-01 and MACRO-SHADOW-01 are not passed.
Next: source recording/adapter replay, feed recovery, atomic account/economic
ledger proof, scoped rule equivalence, configuration/model and learning coverage.

## 2026-10-01 — source evidence implementation (runtime acceptance pending)

Local shared gate PASS: 1,221 tests, 95.47% branch-aware coverage, Ruff, strict mypy
on 148 files, secret/config/mapping/replay gates. Separate private bounded atomic
hash-chain source journals record Kalshi snapshots/deltas, Polymarket books,
Susquehanna REST books and sanitized batches, preserving exact numbers, receive
clocks, market scope and connection epochs. Creator/settlement-user metadata,
participants/order IDs, transport headers, authentication and account traffic
are excluded. Book/state parser replay, concurrency, tampering, privacy rejection,
source failure propagation, backup collision and compressed restore conflicts
are tested. CLI verification prints only public counts/digests.

Archive v2 bundles canonical and sanitized source databases; legacy v1 restores
remain supported. Actual remote source equality must pass before receipt/pruning.
Original unrecognized source files remain protected. New source code has not yet
been deployed; no actual source retention acceptance claimed. Polymarket change
and source control/gap frames remain incomplete, and continuous coverage, account
proof, settlement equivalence, configuration/model and learning still need work.

## 2026-10-01 — partial source runtime and remote recovery verified

Installed committed release b6330cc after the shared 1,221-test gate, 95.47%
coverage and fresh installed-wheel smoke passed. Live Susquehanna deliveries
include extra model, correlation and source-sequence metadata. The initial strict
delivery schema failed closed; the correction retains revision/previousRevision
used by adapter state and discards those extra fields. A regression test covers
this actual shape without persisting private correlation identifiers.

The unprivileged service completed segment dc9364755cd84e4ca81468e026104db5 with
100 canonical events and 16 source records: one Kalshi snapshot, two deltas, eight
Polymarket books, four Susquehanna REST books and one batch. Maintenance uploaded,
downloaded and restored the archive, verified canonical replay and exact source
record equality, then wrote its verified receipt. Source chain 576385d4408e6e5f
12783977a438f113a914ecb7591af94598b43c2d2da0af1a; archive SHA256 ed156c40c2a3eff8
87d61c39f14077ad3fee870c5fd944eb14f811fa141643af. No secrets/account bodies printed.

This is partial source acceptance. Complete control/gap recording, continuous
feed recovery, real account/economic ledger proof, rules, model/configuration and
sustained whole-system shadow remain outstanding. No MACRO or live-order gate
is passed by this result.

Forced main-process SIGKILL triggered automatic recovery to active/running. All
27 pre-crash committed source records survived with an identical chain prefix
(1541a7d43458d70f5e6d84cb531282b7b126afdb8d337d1ef76f1ad835fe5333).
Both GitHub CI runs on b6330cc passed. Source-specific reboot remains untested;
previous canonical reboot acceptance is recorded separately.

## 2026-10-01 — continuous capture implementation (runtime acceptance pending)

The shared gate passed 1,229 tests with 95.48% coverage, Ruff, strict mypy,
secret/config/mapping checks and unchanged foundation replay. Continuous capture
rotates journals separately from feed connection lifetimes, preserves immutable
source/receipt clocks on carried state, serializes threaded REST source writes
with rotation, persists per-segment summaries and links, and measures aggregate
observations while retaining at most 256 diagnostic quotes per continuous feed.
Susquehanna refreshes its token before expiry through a new authenticated join
and authoritative REST resync. Storage failures cancel the whole feed group; a
terminated faulty feed cancels siblings rather than allowing silent partial capture.

Tests cover multiple rotations with one feed invocation, stale carried state,
concurrent source writers, identical backup replay, disk reserve failure, fatal
source privacy rejection, sibling cancellation and planned token renewal.
Official public API docs were read again (canonical OpenAPI SHA256
8c1e510af1c13f03796359cab4facddb0ac073587c7ebb80662ab4a8405c859c):
https://sig.thesuper.market/api/v1/docs documents 3-hour tokens, mandatory REST
resync on refresh, and best-effort revision semantics. Existing Polymarket
snapshot-only recovery remains conservative. Source deltas spanning segments
require prior segments; complete control/gap recording and live acceptance remain
outstanding. No shadow, canary or live-order gate is passed by these local tests.

## 2026-10-01 — live rotation and economic account witnesses

Committed continuous release c94b9f6 passed clean installed-wheel smoke and both
GitHub CI runs before activation on EC2. Actual unprivileged capture completed
two linked segments, 98/102 canonical events and 16/18 source records, with
identical replay and verified S3 archive receipts for each. Kalshi remained on
connection epoch 1 across rotation. Susquehanna/Polymarket still have genuine
reconnects; worker NRestarts=0. This short check is not sustained shadow acceptance.

Read-only economic witnesses add explicitly scoped transactions/collateral
GETs, bounded complete cursor walks, exact-number/schema/scope checks, duplicate
and cycle rejection, repeated witness comparisons and privacy-minimized output.
Nonempty economic history or outstanding collateral prevents a flat-seed claim.
No raw account bodies are persisted. Shared local gate: 1,255 tests PASS, 95.53%
coverage, Ruff, strict mypy on 152 files, secret/config/mapping/replay checks.
This diagnostic does not prove an atomic account checkpoint or grant live orders.
Runtime economic contract verification and true ledger reconciliation remain next.

## 2026-10-01 — Production shadow: fresh election terms and economic read rounds

Status: PASS WITH LIMITATIONS LOCALLY; live-order gate remains closed. Public
Susquehanna server-rendered contract data verifies AL-02's party, district,
election date and tournament assignment. The scoped API omits these terms, so
this specific public-page fallback reads data without executing scripts and
retains only an explicit material allowlist. Bounded traversal, duplicate fields,
ambiguous identity, changed party/date/scope, unknown contract shapes and naive
settlement clocks fail closed. Fresh settlement is 2026-11-04T17:00:00Z versus the
registry's midnight value; the probe reports the mutation and grants no mapping
approval. Terms SHA256: 61dec04c2929f5257b7c3a20b121522a2ae1ba53c735848f17e2f2318ecf119b.

Current official sources checked: https://sig.thesuper.market/api/v1/docs,
https://sig.thesuper.market/markets/318?tournament=midterm-elections,
https://sig.thesuper.market/docs/settlement-and-payouts and
https://predictionscup.com/rules/ (updated September 30). Market-specific
resolution-source clauses remain unavailable in this structured projection.

Deployed 735ff18 read-only economic diagnostic found one complete-history
OPENING_BALANCE deposit equal to tournament seed and no collateral components.
Its repeated order/fill projection checkpoints did not agree; account reconciliation
remains false. No account balances, event IDs or raw account bodies were logged.
An optional five-worker read round preserves ordered cash brackets, sequential
pagination, shared locked budgets and joined completion even on faults. Only one
exact seed-sized OPENING_BALANCE deposit with zero quantity and no order/price or
advance is recognized as initialization; altered amounts and extra events fail.
Kalshi valid gap deltas are now recorded before the unusable-book gate, while
remaining excluded from normalized quotes.

Verification: full scripts/check.py PASS, 1,290 tests, 95.52% branch-aware aggregate
coverage, strict mypy on 154 files, Ruff, secret/config/mapping/replay checks.
Offline sdist/wheel build PASS. Latest deployed service 735ff18 is active with
zero restarts; push and PR CI for 735ff18 passed dependency audit. This is not
sustained shadow acceptance, complete source/control replay or live readiness.

## 2026-10-01 — MICRO-SHADOW-03: typed policy and exact archived replay context

Status: PASS WITH LIMITATIONS LOCALLY. Research TOML schema 2 supplies exact typed
reference blend, uncertainty, edge and timing parameters to captured replay.
Schema-1 artifacts migrate through explicit legacy defaults. Costs still derive
from the research cost model; configured parameters cannot grant mappings,
account reconciliation, positive risk caps or order availability.

Continuous summaries retain the complete public research policy and canonical
configuration hash. Archive schema 3 adds a validated context member containing
that policy, its hash, the exact replay configuration/decision digests and the
previous-segment link. Restore reconstructs the saved typed policy and reproduces
the original digest even after current parameters change. Rehashed but altered
context, injected authority, wrong policy hashes, unknown fields and differing
replay results fail closed. Maintenance compares restored context before a receipt
or pruning, retains legacy summaries without falsely claiming policy archival,
and deletes a new summary only after repeated remote verification. Legacy v1/v2
archives remain supported. The previous-segment link does not make a delta source
segment independently replayable or establish complete wire/control capture.

Package maintenance with the application release so the systemd unit selects
matching code via the same immutable release symlink. Bootstrap waits for an
in-progress oneshot, handles activating/deactivating states and restores the timer
on exit. No CloudFormation resources or live-order authority change here.

Verification: scripts/check.py PASS, 1,345 tests, 95.57% branch-aware coverage,
strict mypy on 158 files, Ruff, secret/config/mapping/replay checks; offline build
PASS. The fresh-wheel check is recorded with release validation. Runtime policy
archive acceptance remains pending. The reference estimator is still untrained;
this checkpoint does not demonstrate profitable calibration or sustained shadow.

Deployed readiness follow-up: 1f45f71 is active with zero restarts. Both CI jobs
passed. Actual three-venue rule reads verified AL-02 identity and the saved
settlement mutation. A bounded parallel economic read succeeded within 30 seconds:
zero orders/fills/positions, one exact opening deposit, unchanged economic history,
zero collateral, shared order/fill checkpoint in the first round, but changed
order/fill projections across repeated reads. Account reconciliation remains false.
An earlier economic read failed closed with generic redacted output; retry succeeded.

## 2026-10-01 — MICRO-EXEC-05: initial flat-seed reconciliation

Status: PASS WITH LIMITATIONS LOCALLY; runtime acceptance pending. Official API
coverage identifies the newest engine event reflected by reporting projections,
not an account-only revision. Repeated reads now compare actual order/fill rows
and require nonregressing checkpoints instead of requiring checkpoint equality.
Different projection clocks are reported separately. Complete pagination within
a view retains its conservative consistent-checkpoint requirement.

Add explicit probe-account --economic --reconcile-initial --state for the narrow
initial flat-account boundary. Derive expected cash from the complete, single
OPENING_BALANCE deposit; compare independently with stable reported cash and
empty repeated orders/fills/positions plus zero collateral. Any other economic
activity, future deposit clock, conflicting local state, changed rows, missing
coverage, slow reads or storage corruption blocks initialization. Persist only
normalized state with private file modes and require exact recovery after append.
Default diagnostics still never assert reconciliation. This explicit operation
can assert only flat_seed_only reconciliation; it does not reconcile a traded
account, supply an atomic snapshot, enable orders or establish canary readiness.

Verification: scripts/check.py PASS, 1,358 tests, 95.60% branch-aware coverage,
strict mypy on 159 files; Ruff, secret/config/mapping/replay checks and build PASS.
Regression tests distinguish engine movement from new orders/fills and reject
checkpoint regression. Expected/observed mismatch, missing opening deposit,
fee activity, changed/future deposits, corrupt persistence and symlink paths fail
closed; a fresh store recovers the exact normalized opening state.

## 2026-10-01 — deployed fb72722 acceptance follow-up

Both CI jobs passed (36910969872 / 36910975422), including dependency audit;
the fresh installed-wheel smoke passed. Explicit initial-account reconciliation
passed on AWS twice in independent processes, recovering private normalized
state at revisions 1 and 2. Complete opening-deposit history, stable cash, empty
orders/fills/positions, zero collateral and nonregressing projection checkpoints
passed within the shared read budget. Database mode is 0600. Scope remains
flat_seed_only: traded-account reconciliation and live-order authority are absent.
Evidence: SSM 2d4d10d9-4b51-41c4-9a12-b9bed882460d and
24448632-1fd7-4a03-91cc-7efd78096e57.

Actual S3 download of segment 5b20380668584b78850bf7999b887c32 passed archive
checksum, restore, saved-policy validation and exact original blocked replay
digest validation. Archive SHA256: 1ca12b17fe699b771fb136fc016504caae059900ba173e54c0d934f443b17485.
Hypothetical-account context remained explicit. These close the initial-account
and policy-archive runtime acceptance tasks; feed health, traded-account ledger,
semantic mappings, calibrated strategy, sustained shadow and canary remain open.

## 2026-10-01 — continuous Polymarket depth recovery follow-up

Status: LOCAL PASS; AWS runtime acceptance pending. Keep the public market
WebSocket open during authoritative REST book refresh after target price-change
or best-bid/ask hints. Invalidate first, require exact token/condition identity
and a snapshot timestamp at least the latest pending hint and previous book.
Coalesce burst hints while allowing at most one public GET per second per market.
REST uses one attempt and a bounded timeout; failures reconnect fail closed.
Preserve actual venue/receipt clocks and sanitized REST evidence. Frames buffered
before the authoritative snapshot remain recorded but cannot roll state back.
Metadata changes still require a fresh subscription and metadata validation.
No arithmetic update semantics or source freshness is invented. Control-source
coverage and sustained network acceptance remain incomplete.

Verification: scripts/check.py PASS: 1,368 tests, 95.57% coverage, strict mypy
on 159 files, Ruff, secret/config/mapping checks and deterministic replay. Focused
cases cover retained sockets, burst coalescing, stale/wrong-identity/malformed
REST responses, HTTP failure, network failure and source privacy/recovery.
Offline deployable sdist/wheel build and fresh installed-wheel smoke PASS.

## 2026-10-01 — AWS Polymarket recovery acceptance and source-hint follow-up

Both cda6ed2 CI jobs passed; committed wheel installed on the existing shadow
worker by SSM 9637b544-633b-40f8-b986-fd8bcc00309a. The worker remained active
with zero supervision restarts. A 55-second public continuous probe
(SSM d59a0ed0-9727-4d7e-a472-1562f96f97b3) handled 826 depth hints, 31 REST
snapshots and 32 normalized observations across two connections, with one failure.
Snapshot ages ranged from 0.055687 to 1.59173 seconds. The improvement is real,
but sustained feed acceptance remains open and the failure cause is unconfirmed.

Follow-up retains strict privacy-bounded price-change and best-bid/ask hints in
the source chain, with their original event and receipt clocks. A reporting
snapshot older than the latest hint cannot produce a quote: keep the book invalid
and retry at the existing one-GET-per-second rate within a five-second window,
then reconnect if recovery remains incomplete. This handles reporting lag without
claiming freshness or applying uncertain delta arithmetic. Remaining control
frames are still not completely covered. Focused synthetic tests distinguish
transient lag recovery from permanent lag timeout and reject private/invalid
hint fields. Follow-up AWS acceptance remains pending.

Full source-hint / bounded-lag follow-up verification: scripts/check.py PASS,
1,382 tests, 95.60% coverage, strict mypy on 159 files, Ruff, secret/config/mapping
checks and deterministic replay. Offline sdist/wheel build PASS. Installed-wheel
check and new remote CI are reported separately.
Fresh installed-wheel replay, repeated-process run and live rejection PASS.

253148f runtime follow-up: both CI jobs passed (36918363779 / 36918371338);
SSM 23bd2d78-a10d-4dfd-96ed-ef34c62f5736 installed the exact committed release.
SSM b50f983a-a66c-4bc6-8703-68cb3cdf3974 verified 55 seconds of actual public
traffic: one connection, zero failures, 144 hints, 24 REST refreshes and
25 normalized observations. All 169 sanitized source records recovered exactly
in a fresh process (chain 7b247acdb8dbba3c2eacf8b7dcd4473546817912bb20e37291ecd25d637ffce2).
No supervision restarts or order authority; mapping approval false. This closes
the short-run same-socket/source-recording acceptance, not sustained busy-market
feed acceptance. S3 and source-specific reboot follow-ups are in progress.

SSM fd0cf0d0-fae0-4e79-b3f9-f2c20ec7e652 initiated a controlled instance
reboot after recording a committed source prefix including four depth hints.
SSM bb29b80e-ca5d-4759-bab3-a77b63a0a5ca verified a changed boot ID, exact
seven-record prefix recovery (50830a3299646956cc01c8f82a715bfa300f75797eae0cae52ffe62104c63092),
retained-volume UUID, active capture and maintenance timer, zero supervision
restarts and normal clock synchronization (4.702 microseconds observed skew).
Actual S3 download/restore of segment 20427495b08e4d5fa3978d83786e0653
restored all 442 source records exactly, including 399 hints and 43 REST books;
original saved policy and blocked replay also verified. Archive SHA256:
62477fdcbebb7789cd1582089722fe79def96f8afdde1bb9d9ff44e9f21f723e.
SSM 112bf7dd-779a-4938-9bcc-e2bce437c24b confirmed postboot integrated
capture includes Kalshi snapshots/deltas, Susquehanna REST/batches and Polymarket
books/hints/REST. Full control-frame coverage and sustained all-venue feed
health remain incomplete. No live-order authority or MACRO pass is inferred.

## 2026-10-01 — account-history links and tournament scope follow-up

PR #15 merged as d039b86 after final f728089 CI passed (36919586580 /
36919592965). Begin codex/traded-account-reconciliation from merged main.

Preserve validated economic exchange/market/component identifiers, settlement
option/type and exact cost basis; discard profile, description and display
metadata. Opening seed initialization rejects any contract/collateral-linked
deposit. Current official OpenAPI Order requires tournamentId: parse it, retain
it privately and enforce requested scope across each order-history page.
Global, foreign, malformed or missing order scope fails closed. Reported quantity
is executable remainder while open and a reduced reported size when closed; it
is not original submitted quantity and cannot alone resolve UNKNOWN status.

Verification: scripts/check.py PASS: 1,402 tests, 95.61% branch-aware coverage,
strict mypy on 159 files, Ruff, secret/config/mapping checks and deterministic
replay. Offline sdist/wheel and fresh installed-wheel smoke PASS. This fixes
current read schemas and retains ledger provenance; it does not yet reconcile
a traded account, infer requested quantity, resolve UNKNOWN or enable orders.

## 2026-10-01 — independent closed-purchase account proof

Derive cash and position cost from the complete opening deposit and verified
BUY fills; cross-check exact economic trade fingerprints, closed tournament
orders, repeated account reads and reported position cost. YES-denominated fill
prices drive NO cost via the complement. Ambiguous NO economic-price matches
fail closed. Do not infer original requested quantity from reduced order size.

The explicit --verify-purchases --economic --state path stores only normalized
private snapshots and verifies recovery. It refuses to erase pending local order
state. All purchase results keep account_reconciled and order authority false.
Sells, opposite-side netting, settlements, fees, collateral and open orders are
unsupported; immutable economic-event history and complete lifecycle recovery
remain unfinished. Actual live nonflat-account acceptance is not claimed.

A corruption witness exposed a connection leak when SQLite PRAGMA setup fails;
the connection now closes before propagating the redacted failure. Original
corrupt bytes remain unchanged. Synthetic tests cover exact NO costs, reordered
history, fractional precision, mismatches, unsupported activity, pending orders,
invalid scope before reads and durable recovery.

Verification: scripts/check.py PASS, 1,447 tests, 95.60% branch-aware coverage,
strict mypy on 162 files, Ruff, secret/config/mapping checks and deterministic
replay. Offline build and fresh installed-wheel smoke PASS. PR #16 CI and AWS
acceptance pending. No new MACRO pass or order-stage approval is inferred.

## 2026-10-01 — complete read-only order lifecycle totals

Purchase proof 2888f37 CI passed both jobs (36923540489 / 36923546543).
Refreshed the current official API documentation directly before extending the
GET-only transport with validated order detail and order-fill paths. Every
response must match the expected tournament, order and exchange. Collect complete
bounded pages with consistent projection/totals, bracket unchanged order details
and reread the first fill page with nonregressing projection. Compare summed
outcome-signed fills and exact weighted price with whole-order lifecycle totals.
Null fill prices or an average that cannot be corroborated exactly fail closed.

The result remains a private diagnostic witness. No original requested quantity
is inferred from a remainder; no terminal cancellation reason is inferred from
closed or missing orders. Original command journaling, cancellation/expiry
witnesses, account linkage and integrated UNKNOWN recovery remain unfinished.
Actual owned-order runtime validation is pending; synthetic tests are explicit.

Verification: scripts/check.py PASS, 1,489 tests, 95.64% branch-aware coverage,
strict mypy on 164 files, Ruff, secret/config/mapping checks and replay. Offline
build and fresh installed-wheel smoke PASS. Follow-up CI pending; no order calls.

## 2026-10-01 — MICRO-EXEC-06: durable original intent and known-ID recovery

Preserve the complete original PlaceOrderCommand, idempotency key, caller risk
provenance and account/config/mapping/model revisions in a private 0600 SQLite
WAL journal before any submission transition. Append complete normalized order
witnesses and lifecycle events transactionally with FULL synchronous writes,
source idempotency, optimistic revision checks and a verified hash chain. Replay
revalidates schemas, commands, financial evidence and every state transition.
Registration is caller-asserted provenance, not execution authorization.

Submitted/cancel-pending restart states become UNKNOWN. Any unresolved outcome
blocks new registrations and submission of previously prepared orders. Expired
commands cannot submit. Read-only recovery requires a previously recorded venue
identity, fresh scoped stable reads, whole-share fills, exact original BUY-limit
matching, fill-price bounds and monotonic fill identities. Known open orders can
recover acknowledged/partial; a closed order with the full original quantity can
recover filled. Persisted complete fill prices/totals replay across process reopen.

Lost acknowledgement without ID, closed partials, expired-open orders, SELLs,
market orders and fractional recovery stay unresolved. No live transport or
portfolio reservation integration exists yet. Local hashes detect corruption,
not authenticated suffix deletion. The journal fully replays at most 10,000
events and is not a production throughput claim. Runtime owned-order acceptance
is pending; actual live order/cancel endpoints were never called.

Regression fixes: block previously prepared submissions while another order is
UNKNOWN; preserve original state after failed submit commit; close failed SQLite
setup; reject unknown stored fields, scope/cursor mutations and invalid transitions
even with valid local checksums. An actual subprocess exit immediately after
committing SUBMITTED recovered UNKNOWN, without guessed identity or replacement.

Changed files: execution/intent_store.py, execution/recovery.py, adapter order_reads.py
and integration/test_durable_order_recovery.py. scripts/check.py PASS: 1,538 tests,
95.53% branch-aware coverage, strict mypy on 167 files, Ruff, secret/config/mapping
checks and deterministic replay. New journal/recovery coverage 92.70%. Offline
sdist/wheel and fresh installed-wheel smoke PASS. CI pending. MICRO complete
for this stated scope; MACRO-EXEC/CANARY and full account authority incomplete.

## 2026-10-01 — MICRO-EXEC-07: placement and terminal recovery evidence

Verified unchanged official OpenAPI digest before implementation. A successful
engine receipt binds to the exact original request digest; the same idempotency
key may restore a missing venue ID, but receipt identity alone leaves UNKNOWN
until scoped fresh complete REST order/fill evidence corroborates it. Store
normalized receipt financial fields and reject replay drift. No POST/DELETE
network transport or automatic retry was added; receipt tests are synthetic.

Preserve original requested and explicit admitted quantities separately. Accepted
size comes only from a validated receipt, never from reported remainder. Fill
transitions and reconciliation obey the admitted bound while retaining the full
original command. Old snapshot wire formats/replay hashes remain unchanged when
no admission evidence exists; new admission evidence is persisted and hashed.

A matching successful cancellation receipt discards its private message and waits
for a fresh closed complete fill witness. A still-open read retains UNKNOWN;
full-fill races resolve filled. Explicit SelfTradePrevented receipts can explain
closed partials. Expiry requires repeated complete scoped status=expired history
membership, consistent paging/checkpoints, matching order details and a fresh
complete fill reread. Timestamps or absence alone never classify expiry.

Relevant contract/integration/property/restart tests pass, including resized full
fill, invalid receipts, source-digest mismatch, terminal conflicts, paging cycles,
page/time budgets, stale projection, interruptions after expiry evidence and
private-message removal. scripts/check.py PASS: 1,596 tests, 95.48% coverage,
strict mypy on 173 files, Ruff, secret/config/mapping checks and saved replay
baselines. Recovery-boundary coverage 94.24%. Offline sdist/wheel and fresh
installed-wheel smoke PASS. CI and actual owned-order acceptance pending.

Account ledger/reservations and production dispatch/startup remain incomplete.
SELL/market/fractional lifecycle support remains conservative. No MACRO-EXEC or
canary pass and no order authority are inferred. Next: durable account linkage.

## 2026-10-01 — MICRO-EXEC-08: linked purchase account cash holds

Join complete bounded one-side BUY histories to a verified immutable view of all
durable intents. Every observed order requires a unique original command and
matching scope, limit, side, lifecycle and fill identities/quantities. Derive cash
and position cost independently from the opening deposit and matched economic
trade rows. Explicitly opt into open orders only for this linked proof; the older
closed-purchase default is preserved. Open reported quantity is a remainder.

Verified acknowledged/partial orders reserve admitted unfilled quantity at the
original limit. Unsent, unresolved and unverified rejected commands conservatively
retain full original notional. Terminal holds release only after matching complete
account fills and explicit lifecycle evidence. Over-reservation fails closed.
Bracketing detects journal changes, and persisted snapshots retain all local orders
and reject erasure or regression of prior identities, admission and fills.

Read-only CLI: probe-account --verify-purchases --economic --state PRIVATE_PATH
--intents PRIVATE_PATH. Output contains verification flags, never cash, commands
or account identifiers. No submission authority, atomic risk admission, immutable
economic-event history or full traded-account reconciliation is claimed. BUY
netting, SELL, settlement and collateral remain unsupported in this narrow proof.

Verification: scripts/check.py PASS: 1,641 tests, 95.43% branch-aware coverage,
strict mypy on 176 files, Ruff, secret/config/mapping checks and frozen replay.
New budget module coverage 97%. Offline sdist/wheel and installed-wheel smoke
PASS. Prior receipt/expiry 3d1f408 passed both CI jobs; this follow-up CI pending.
Next: immutable economic history and atomic single-writer risk admission.

## 2026-10-01 — MICRO-EXEC-09: atomic immutable economic-history persistence

Persist only normalized financial rows, canonical Decimal strings, timestamps and
scoped event identities alongside account snapshots in one FULL-sync WAL SQLite
transaction. Every later complete history must retain all prior event identities
and financial fields exactly. Missing/revised events, scope changes, invalid
financial schemas and corruption block append and startup recovery. A durable
first-revision boundary detects deletion of the entire economic witness table
while account state remains; witness revisions remain contiguous through latest
account revision. Account writes cannot subsequently omit economic evidence.

Idempotent sources retain their original account/history pair, including retries
after newer observations. Failed financial insertion rolls back the account row
and boundary together. Monetary normalization is independent of caller Decimal
precision. No display/profile text, raw responses or credentials are persisted.
The read-only purchase probe now uses this atomic persistence path.

Verification: scripts/check.py PASS: 1,681 tests, 95.56% branch-aware coverage,
strict mypy on 178 files, Ruff, secret/config/mapping checks and deterministic
replay. Economic codec coverage 98%; state store 92.93%. Offline sdist/wheel and
fresh installed-wheel smoke PASS. d1ee0e4 passed both CI jobs. Follow-up CI pending.

Incomplete: atomic risk admission, full financial ledger (netting/SELL/settlement/
collateral), runtime startup/dispatch and live-owned-order acceptance. Local
checksums and revision boundaries are corruption detection, not an authenticated
external anchor. No account authority, live orders or infrastructure deployment
was enabled. Next: atomic admission against linked account evidence.

## 2026-10-01 — MICRO-EXEC-10: atomic bounded BUY cash admission

PR #16 merged as 5718510 after both exact-head CI jobs passed; merged tree matches
0d07645. Continue on codex/atomic-cash-admission. Reserve/register within the same
SQLite BEGIN IMMEDIATE transaction as original commands. Require a fresh latest
account revision/hash, retained immutable financial evidence, explicit linked
purchase proof scope and exact journal/account order agreement. Recompute cash
admission on replay from retained evidence; failed checks/inserts roll back.

Enforce order, conservative gross cost and minimum cash caps, including explicit
fee reserves. Previously admitted orders retain their holds; verified partial
fills reduce notional while terminal outcomes retain unproved fees. Unresolved
orders and active legacy commands without a verified cash reservation block new
admission. A concurrent two-decision test permits only one registration against
the same account revision. The regular register API remains caller-asserted and
never acquires cash admission by inference.

Verification: scripts/check.py PASS: 1,700 tests, 95.49% branch-aware coverage,
strict mypy on 180 files, Ruff, secret/config/mapping checks and frozen replay.
Cash-admission module 92.47%. Offline sdist/wheel and fresh installed-wheel smoke
PASS. Includes bracketed probe-to-admission integration using one private database.

Incomplete: production scenario/strategy/mapping/approval gates and dispatch;
full economic ledger; owned-order acceptance. Cash admission alone grants no
submission authority. Account proof scope is internal caller provenance, not
cryptographic attestation. No live orders or infrastructure deployment occurred.

Read-only AWS check: capture active with zero restarts, disk 2% used. Maintenance
latest run verified archive/heartbeat, but start-limit-hit was observed because
five starts per 600 seconds conflicts with the one-minute timer. Feed freshness
was false for all three venues; shadow readiness remains false. Next: correct
supervision rate window and inspect actual source freshness while continuing
production recovery/risk wiring.

## 2026-10-01 — MICRO-AWS-04: correct scheduled maintenance rate limiting

Read-only SSM diagnosis found start-limit-hit on the existing maintenance oneshot.
StartLimitIntervalSec=600/StartLimitBurst=5 blocks its healthy one-minute timer
starts. Official systemd unit documentation confirms rate limiting includes all
starts, not only failures/restarts. Change the bounded window to 60 seconds while
retaining five-start protection; the timer still imposes a minute after inactivity
and the oneshot does not overlap itself. A regression check validates that the
configured rate budget permits the nominal timer cadence.

Apply the correction to the existing worker through a narrow persistent unit
drop-in, verify systemd syntax, reload and clear the stale failure counter. SSM
20a0bebf-c345-4943-83d4-b814ec5364e2 succeeded and reports 1min/five starts. No AWS
resources, stack updates, network ports or orders were created. A latest run
verified remote archive/heartbeat; successive timer-window acceptance is pending.

Fix a CI-only flaky privacy assertion: a two-digit identifier search can match
the hexadecimal address in object repr. Require the actual default object repr
contract instead. Cash-admission push CI failed on that pre-existing assertion;
its PR CI passed. Full follow-up gate PASS: 1,701 tests, 95.49% coverage, strict
mypy on 180 files, Ruff, secret/config/mapping checks and frozen replay.

Source freshness diagnosis shows Polymarket fresh (~2.3s), Kalshi stale (~51.8s)
and no retained Susquehanna quote in the active segment. Capture runs without
restarts; that does not imply healthy feeds or shadow readiness. Continue source
gap/control diagnosis and production startup/dispatch gating.

Official source: https://raw.githubusercontent.com/systemd/systemd/main/man/systemd.unit.xml

## 2026-10-01 — MICRO-DATA-09: full competition discovery and shared stream probe

Implement complete bounded tournament catalogue reads and a read-only
probe-competition CLI, optionally probing all discovered market topics. Validate
all pages and reject duplicate IDs/exchanges, cursor cycles, changing totals,
oversized catalogues and incomplete termination. The competition watchlist covers
all 237 registry entries without approving reference exceptions; four rows retain
unavailable canonical keys because their election date is absent.

Add independent per-topic state and a shared-credential 25-topic socket probe.
REST bootstrap/recovery runs alongside receiving and heartbeats. Gaps remain
latched until a valid REST recovery, including when another gap arrives while a
read is in flight. Subscription, heartbeat, scope, malformed message and REST
failures invalidate the affected shard. Token expiry is checked before connecting.
No order transport, financial authority, production capture or model promotion
is introduced.

Fix current live catalogue parsing: thumbnailUrl is present in the official
schema and authenticated response. Validate/discard it, retaining legacy replay
compatibility and rejecting arbitrary new fields. An authenticated first page
reports 237 contracts. A later full catalogue diagnostic hit a 10-second read
timeout; live full-catalog/stream acceptance remains incomplete. A diagnostic
used the previous installed release, not this new artifact.

Verification: scripts/check.py PASS, 1,751 tests, 95.53% branch-aware aggregate
coverage, strict mypy on 187 files, Ruff, secret/config/mapping checks and unchanged
frozen replay. Catalogue and multiplexer modules 100%; shared stream 99.38%.
Simulated 237-market initialization uses ten sockets and one token load. Failure
tests include a gap during a REST read and shard invalidation. Offline sdist/wheel
build PASS; fresh-wheel dependency installation failed on network access and
requires retry/CI verification before deployment.

PR #17 merged e7037bf after both exact dafa75f CI checks passed. Existing AWS
maintenance now reports successful repeated timer runs with the corrected rate
window. Capture remains on 253148f; unhealthy feeds and zero live authority remain
visible. No live orders, infrastructure deployment or resource creation occurred.

Next: live full-market acceptance, durable shared capture/reference feeds, then
the connected risk/order/account path under explicit small spending limits.

## 2026-10-01 — MICRO-EXEC-11: selected canary policy and netting admission boundary

Encode the user-selected 100 SUSQies per order / 1,000 combined cap in strict,
immutable config/canary.toml policy loading. Enforce a policy ceiling against
those approved amounts and at least 99,000 cash. The policy specifies BUY limits,
one outstanding order and no position netting; its checker grants no send
authority. The runtime outstanding-order gate and complete trading path remain
unfinished. Existing research/shadow config retains zero submission authority.

Cash admission now rejects complementary purchases against positive inventory or
possibly executable opposite-side orders, because venue netting would enter an
unsupported economic ledger path. Empty positions and correctly proved terminal
history retain supported behavior. Also redact realtime bootstrap failures at
the CLI boundary.

Verification: 1,774 tests PASS, 95.52% branch-aware coverage, strict mypy on 190
files, Ruff, secret/config/mapping checks and frozen replay. Targeted policy,
netting and admission tests: 42 PASS. Canary config coverage 100%; cash admission
93.07%. The full-competition 68b2af0 release separately passed fresh-wheel smoke,
both cc56354 CI runs and remote manifest/dependency/replay validation.

Actual AWS full-catalogue/stream probe: all 237 open markets exactly match the
registry and all 237 subscriptions were acknowledged; 251 updates observed. Only
11 markets initialized over REST before all ten shards failed. This is not full
book acceptance. SSM 0bf3b7bd-43f2-4332-bd4e-8b95e0d1bb21; read-only release staged
at /opt/susqali/releases/68b2af0, active capture still 253148f. Diagnose live stream
and REST failures; do not equate subscription count with usable market coverage.
No order endpoint, resource creation or infrastructure stack deployment occurred.

## 2026-10-01 — MICRO-DATA-10: bounded shared REST recovery

Recover transient market reads independently, with four concurrent reads and at
most three attempts per failure sequence. Keep gap invalidation latched until a
clean REST recovery. Permanently reject invalid schema/identity for that market;
socket/message faults invalidate the shard. Add redacted fault categories and
nonzero CLI exits for incomplete stream or catalogue acceptance.

Verification: 1,780 tests PASS, 95.61% branch-aware coverage, strict mypy on 191
files, Ruff, secret/config/mapping checks and unchanged frozen replay. Offline
sdist/wheel build and fresh installed-wheel smoke PASS, including canary policy
validation. Regression cases cover transient retry exhaustion, unrelated market
survival, invalidation during reads and CLI acceptance failures.

Live evidence: SSM c53187fd-269b-4d15-ba99-7a3cd1e9e367, a 30-second one-market
probe initialized/subscribed one market and received two updates, with three
successful REST reads and no failures. Full 237-market acceptance remains pending
on this tested follow-up. No live orders were placed.

## 2026-10-01 — MICRO-EXEC-12: durable one-outstanding-order admission

Connect the canary's one-order policy to atomic durable cash admission. Include
pending risk-approved reservations in the count, persist the selected limit and
verify it again on replay. Preserve old journal records with their original
three-field cash policy. Terminal rejected/filled/cancelled/expired states release
the count; this does not weaken conservative spending holds or unresolved-state
rejection. Idempotent retry of the same reservation does not create another order.

Verification: 1,789 tests PASS, strict mypy on 192 files, Ruff, secret/config/mapping
checks and frozen replay. Offline wheel/sdist build and fresh installed-wheel smoke
PASS. New integration tests cover restart, fresh account revisions, pending and
acknowledged orders, rejected-order count release and bounded typed limits.

PR #19 merged 1b0add6 after both exact 006297f CI runs passed. That tested release
was staged on the existing worker and passed manifest/dependency/config/replay
validation. Full-market CLI acceptance failed at catalogue retrieval with a
PublicReadError before socket startup; a bounded read-only diagnostic is running.
Continuous capture remains 253148f. No orders or new infrastructure were created.

## 2026-10-01 — MICRO-DATA-11: bounded catalogue bootstrap retry

The staged full-market CLI probe failed before socket startup on a network read;
the diagnostic confirmed the failure stage was catalogue retrieval. Add bounded
per-page transient retries without resetting the cursor or accepting partial
catalogues. Retry only fixed network failures and transient HTTP statuses; keep
schema, authentication and identity rejection immediate.

Verification: 1,798 tests PASS, strict mypy on 192 files, Ruff, secret/config/mapping
checks and frozen replay. Offline build and fresh installed-wheel smoke PASS.
New tests verify same-cursor recovery after two transient failures, bounded
exhaustion, and immediate rejection of nontransient transport errors.

PR #20 merged 3aefa41 after both exact f804c6e CI runs passed. The separate bounded
live diagnostic e4d1883a-a7f3-461f-b58c-1e02fc1f7b92 remains pending; no full-market
stream acceptance is claimed. No live orders or new infrastructure were created.

## 2026-10-01 — MICRO-DATA-12: scoped read-only leaderboard monitoring

Add documented GET leaderboard transport, strict current all-time P&L schema,
tie-aware rank/cutoff reporting, one optional rank-targeted page, observation
duration checks and immutable private recordings. Add monitor-leaderboard with
one default reading or up to twelve bounded readings. Report API-unranked accounts
with null P&L/gaps, never invented zero performance. Risk sizing/order authority
remain disabled and existing spending limits are unchanged.

Verification: 1,850 tests PASS, strict mypy on 197 files, Ruff, secret/config/mapping
checks and frozen replay. Offline wheel/sdist build and fresh installed-wheel
smoke PASS. New tests cover ties, Decimal P&L, pagination mutations, replay,
permissions/conflicting recordings, HTTP failures, stale observations, unranked
accounts, wrong filters and bounded CLI polling.

Official OpenAPI verified via SSM 65840c13-965d-42d0-909d-45c39c230291. Authenticated
live GET shape verified via 790bf7e8-5260-4952-9536-ee2640cd433f: HTTP 200, 593 ranked
participants, 100 rows, correct all/pnl/unfiltered/current scope; this account is
unranked. No raw profile data or authentication was printed.

Prior full-market recovery diagnostic e4d1883a-a7f3-461f-b58c-1e02fc1f7b92 completed:
237 acknowledged subscriptions, 85 initialized books, 6,171 updates, no failed
market IDs/shards, and 46 REST transport failures. Full initialization remained
false. PR #21 merged 22eaf07 after both exact 537f20d CI runs passed. Continue
continuous full-market capture, verified valuation/account inputs and execution
integration. No orders, resource creation or infrastructure deployment occurred.

## 2026-10-01 — MICRO-DATA-13: bounded whole-market continuity observation

Keep whole-tournament sockets open for a configurable bounded window up to 30
minutes, retaining the existing five-minute default. Preserve shared REST budget,
generation-race invalidation and token-expiry margin. Add the count of REST
snapshots discarded after a concurrent invalidation. No reconnect promotion,
account authority or order path is implied.

Verification: 1,857 tests PASS, strict mypy on 197 files, Ruff, secret/config/mapping
checks and frozen replay. Offline build and fresh installed-wheel smoke PASS.
New cases cover 301/1,200/1,800-second observations, strict upper/type bounds and
the invalidation-race counter. Existing 237-market/socket/retry cases still pass.

PR #22 merged ad4be70 after both exact abec4b7 CI runs passed. The immutable
abec4b7 release passed worker installation/config/replay checks. Installed
monitor-leaderboard returned a valid private recording (SSM
2631164f-38e0-4803-80b4-b0640cbbe0c5), 623 ranked participants, and this account
unranked. Bounded twelve-reading monitoring was started on the existing worker
at five-minute intervals, transient unit susqali-leaderboard-monitor; SSM
3e3a8a5e-58d2-4104-b41b-f47445b9ed1d reported active/running. Spending and order
authority remain unchanged. Resume the main live-data/execution integration.

Post-integration: PR #23 merged 29bef94 after both exact 043ce30 CI checks passed.
The exact archived release passed remote installation/config/replay validation
(SSM 457fd2ac-0145-4ef9-9a57-19155b3eb838). A 1,200-second whole-market read-only
continuity probe was started as SSM 976e43de-7364-4092-a2e3-dc537cde9cd7; its result
is pending, not whole-stream acceptance. Next work is connected execution/account
integration while that bounded probe runs. No orders or infrastructure creation.

## MICRO-EXEC-SUBMISSION-CLAIM — 2026-10-01

Connect durable cash reservation to a write-ahead submission coordinator using
an injected transport and mandatory caller gate. Claim uniquely under the SQLite
write lock; reject stale/changed account evidence before send. Competing callers
cannot reuse an idempotent ingestion event as permission to send twice. All
ambiguous outcomes retain holds and require order/fill/account recovery.

Verification: 1,872 tests PASS; strict mypy on 199 files, Ruff, secret scan,
config/mapping checks and frozen replay PASS. Offline build and fresh
installed-wheel smoke PASS. Fifteen new integration cases cover simultaneous
dispatch, no resend, pre-claim refusal, post-claim halt/delay, process death,
transport/HTTP/schema faults, and receipt-to-scoped-fill recovery. Coverage 95.66%.

Production transport and strategy/mapping/feed/scenario/live-stage gate are not
yet connected. This module has no network implementation or CLI entry point.
Whole-market continuity observation remains pending. No live orders were sent.
Next: complete production gate and transport wiring, supported account lifecycle
and connected shadow acceptance before the canary gate.

## MICRO-EXEC-HTTP-TRANSPORT — 2026-10-01

Implement a fixed-host, single-attempt POST transport bound to one original
tournament BUY limit command under the 100-SUSQie order cap. Require an explicit
just-before-send authorization callback, reject modified request bytes and
redirects, and bound timeout/response size. Reserve request capacity without
waiting for a rate window or another reader lock, avoiding stale queued sends.
HTTP errors discard private bodies; 429 applies cooldown; no automatic retry.
No production CLI or live runtime is wired to this transport.

Current official public /orders schema and bearer auth were rechecked through
SSM a8eb14f0-ff39-4e4b-b60a-3ee69551999e. No authenticated order endpoint was
called. PR #24 merged 9a0ba0e after both exact eb66f6c CI checks passed.

Verification: 1,897 tests PASS; strict mypy on 201 files, Ruff, secret/config/
mapping checks and frozen replay PASS; coverage 95.67%. Offline build and fresh
installed-wheel smoke PASS. Twenty-five added cases cover byte/scope binding,
preflight refusal, locked/saturated/cooling budgets, HTTP/network/size failures
and coordinator-to-HTTP receipt handling with a synthetic opener.

Leaderboard monitoring remains active (SSM e67c6688-d833-46cb-a407-97b30d2e9137),
628 ranked participants and this account unranked at 03:06 UTC. Whole-market
continuity observation is pending. Production strategy/feed/mapping/account
gates and connected shadow acceptance remain unfinished. No orders were sent.

## MICRO-DATA-BOOTSTRAP-REPLAY — 2026-10-01

Buffer streaming packets while each REST read waits/runs, bounded to 64 packets
and 256 KiB wire bytes per active read. Replay complete batches against the REST
book starting from the delivery revision observed before the request. Preserve
monotonic exchange book versions; first-cursor recovery requires full pushed
books for every exchange. Gaps, compact/dirty, expiry, settlement, invalid scope
and buffer overflow cannot initialize a usable market. Counters distinguish
replayed snapshots from discarded snapshots and overflow.

Verification: 1,911 tests PASS; strict mypy on 203 files, Ruff, secret/config/
mapping checks and frozen replay PASS; coverage 95.64%. Offline build and fresh
installed-wheel smoke PASS. Fourteen new cases exercise contiguous in-flight
updates, newer REST books, initial full-book coverage, memory bounds and every
invalidating hint. The 237-market socket/retry/gap cases still pass. Live API
acceptance is pending, not implied by synthetic tests. PR #25 merged 5ab0575
after both exact 0363569 CI checks passed. No orders were sent.

## MICRO-DATA-TRANSIENT-READ-RECOVERY — 2026-10-01

The 1,200-second 043ce30 probe finished with 237 subscriptions, 174 initialized
books, 21,287 updates, 381 superseded REST reads, 292 transport failures and 15
failed markets (SSM 976e43de-7364-4092-a2e3-dc537cde9cd7). It did not pass whole-
stream acceptance. PR #26 merged 65a052b after both exact c9a40ca CI checks passed;
the immutable c9a40ca release passed worker installation/config/replay checks
(SSM e9f1730d-35bf-401b-b632-345b050c826a), without switching the old capture worker.

The real linked-account probe failed, and a fixed-classification diagnostic
confirmed network_unavailable (SSM db6ff065-e663-4824-8892-1440fb3531ba and
f7ccac23-cb8b-4eec-8f0b-50ac8ecaa8ad). No account proof is claimed. Add at most
three attempts to scoped account GETs only, retrying network failures and
HTTP 500/502/503/504 with one/two-second delay. Preserve cursor/scope, paired reads,
complete history and the 30-second consistency boundary. Authentication/schema/
scope errors and 429 do not retry. Market REST recovery now pauses a minute after
three transient failures and tries again; schema failures stay disabled. Every
market remains stale until validated recovery, under the same shared read budget.

Verification: 1,931 tests PASS; strict mypy on 206 files, Ruff, secret/config/
mapping checks and frozen replay PASS; coverage 95.64%. Offline build and fresh
installed-wheel smoke PASS. Twenty added cases cover bounded transient GET retry,
identical scope/cursor, refusal of schema/auth/rate faults, recovery after market
cooldown and account mismatch after retry. Remote acceptance remains pending.
No orders or infrastructure resources were created.

Post-integration: PR #27 merged 1bf1cd6 after both exact 70c1d78 CI checks passed.
The immutable release passed worker installation/config/replay checks (SSM
4593a6d8-e1b1-4f04-a235-714794de4c5a). The retrying account read completed (SSM
ef9a7a6f-e8ef-4b8a-8274-b508135a710b): membership/cash/positions/orders/fills and
economic history checks agree, zero orders/fills/positions, but the read exceeded
30 seconds. No linked account proof was persisted, and no account readiness or
live authority is claimed. A 300-second repaired whole-market probe is pending.
Next: reduce and measure account read latency, wire validated decisions into
production control/account gates, and complete connected shadow acceptance.

## MICRO-EXEC-FIRST-CANARY-PLAN — 2026-10-02

Bind the financial engine to durable first-order reservation. Require a flat
account and empty intent journal, recompute at the actual planning time, derive
cash/portfolio inputs from the supplied stored snapshot, clamp money limits to
the immutable canary policy, bind decision/config/account provenance, and require
the fee hold inside financial worst-case risk. Reserve exactly the approved
side, price and quantity; the store verifies financial evidence atomically.
No model/mapping promotion, submission authority or production CLI is added.

Verification: 1,942 tests PASS, strict mypy on 208 files, Ruff, secret/config/
mapping checks and frozen replay PASS; coverage 95.65%. Offline build and fresh
installed-wheel smoke PASS. Eleven new cases cover the exact binding and refusal
of stale data, unapproved mappings, kill switch, optimistic cash, fee undercount,
scenario/policy/provenance changes and unlinked financial evidence.

The repaired release startup diagnostic completed catalogue/identity/session
checks, then observed 181 subscribed markets, 16 initialized books, 9 socket/
message faults and 23 transport faults in 300 seconds (SSM
e0781d4c-d12f-48b8-8532-5c85db1066e8). Successful diagnostic process exit is not
whole-stream acceptance. The ordinary repaired probe failed during startup
(SSM e39dfad1-5106-4abb-a9e5-92bb3384a6e4). Continue fixed-classification socket
diagnosis and account read latency measurement. Live trading is not ready; the
October 1 target was not met. No orders were sent.

Post-integration: PR #28 merged a50cd37 after both exact 30755f2 CI checks passed.

## MICRO-DATA-BOUNDED-CHANNEL-JOINS — 2026-10-02

Read-only diagnostics separated startup failures. Full catalogue page one returned
HTTP 200 in 1,465 ms; page two timed out three times at about 10 seconds (SSM
20afb170-d789-4882-9d8a-3e94265431cb). This was availability failure, not evidence
of a schema change. Account endpoint timing found HTTP-open timeouts on INFO and
all five parallel economic views; later requests returned successfully, but the
paired observation exceeded 30 seconds (SSM b491b0df-ff5b-40f8-97f2-64299bed4ac0).
A fresh repeated linked proof also exceeded that boundary (SSM
1932ff3e-bba3-4864-97ff-cfd67af9ba3f). No valid account proof was persisted.

A 100-market first-page socket diagnostic disabled REST bootstrap explicitly.
It received 54 acknowledgements and four subscription timeouts, rather than a
schema/socket-close error (SSM 385c6903-c222-4db3-84b2-b70be4c5818b). Its deliberate
REST failures and partial catalogue cannot establish whole-system acceptance.

Bound outstanding private joins to four across all shards and one per socket,
waiting for each exact acknowledgement before sending another. Give each pending
join a bounded 30-second allowance inside the unchanged whole-run deadline.
Receiver and heartbeat tasks remain active. Pending, rejected and timed-out
channels still cannot supply usable books. Current Supabase official settings
and protocol documentation confirm private joins incur authorization checks;
the benefit on this venue remains to be measured, not assumed.

Verification: 1,943 tests PASS; strict mypy on 208 files, Ruff, secret/config/
mapping checks and frozen replay PASS; coverage 95.65%. Offline build and fresh
installed-wheel smoke PASS. A delayed-acknowledgement 100-channel test verifies
the global and per-socket bounds; 237-market initialization, acknowledgement
scope, rejection, timeout, heartbeat and stale-book tests remain passing.
Live acceptance pending. No orders or infrastructure resources were created.

Post-integration: PR #29 merged 5876860 after both exact 4c85a34 CI checks passed
(36963773971 and 36964300790). The immutable wheel release passed worker manifest,
installation, configuration and replay checks (SSM
81468feb-b69b-4f78-a430-d4961b09f561), without switching the capture worker.
Its first socket verification failed on catalogue network availability before
opening sockets (SSM 3d46100d-c6d9-4be3-856a-4957ca6bace8). A registry-topic-only
diagnostic also failed at tournament identity bootstrap (SSM
5e29c806-d411-49fc-a0a1-3eb2e7287958); it made no catalogue or book readiness claim.
Three bounded fresh account attempts were launched (SSM
9c9e0b58-9679-4539-a411-0e72a83552f1), along with credential-free public endpoint
timing (SSM e347b612-2ba7-43e2-a3fc-c84ea53ca049). Their results are pending:
the AWS MCP session expired at 04:27 UTC and requires browser login renewal.
Do not infer successful acceptance or account persistence from job launch.

AWS browser login renewed the existing Susqali profile; MCP reads succeeded again.
All three fresh account attempts failed to establish a proof: attempt one failed
after 53,032 ms, attempt two completed after 72,520 ms but exceeded the consistency
window, and attempt three failed after 75,180 ms. None persisted a linked proof.
Credential-free network timing returned public docs HTTP 200 in 249 ms and API
HTTP 401 in 117 ms, with TCP/TLS under 20 ms. This narrows the investigation to
the authenticated request path, without proving a venue-wide outage or its cause.
A fixed-classification registry socket diagnostic is pending (SSM
1169e304-af12-47a0-99e2-733bd6df72be); no current catalogue/book acceptance claimed.

## MICRO-DATA-SAFE-SOCKET-REASONS — 2026-10-02

Retain counters for an explicit allowlist of fixed subscription/protocol reasons
alongside the existing shard-failure totals. Walk nested task-group exceptions;
discard arbitrary exception messages. This makes timeout versus rejection/scope/
heartbeat failures visible without diagnostic monkeypatches or private headers.
Failure handling and invalidation remain unchanged.

Verification: 1,945 tests PASS; strict mypy on 208 files, Ruff, secret/config/
mapping checks, deterministic replay, offline build and fresh installed-wheel
smoke PASS. Existing fault injections assert the precise labels, and two new
cases verify known labels versus suppression of a private exception string.
Live readiness remains false. No orders or infrastructure resources were created.

The fixed-classification registry-topic diagnostic completed with all 237 channel
acknowledgements, 518 updates and zero socket/message faults (SSM
1169e304-af12-47a0-99e2-733bd6df72be). REST bootstrap was intentionally disabled:
its 1,106 synthetic transport failures, zero initialized books and stale-market
list are not venue failures or whole-system acceptance. Current catalogue rules
were not validated by this diagnostic. A real full-catalogue/REST/stream probe of
the merged bounded-join release is now running for up to 1,200 seconds (SSM
1962ddac-5ec1-4d2c-a567-bfe59226807a). Account readiness remains false.

Post-integration: PR #30 merged 42b9ca6 after both exact a19ee7b CI checks passed
(36965777847 and 36965780654). The real full-stream run failed before sockets:
catalogue pages one/two returned HTTP 200 in 1,666/1,059 ms, then page three timed
out three times at about ten seconds. Complete catalogue/book acceptance remains
false (SSM 1962ddac-5ec1-4d2c-a567-bfe59226807a).

## MICRO-EXEC-CANCELLATION-DISPATCH — 2026-10-02

Commit a unique cancellation claim before I/O for an acknowledged or partially
filled known tournament order. Require explicit gates before and after the claim;
check concurrent journal changes before sending. Bind one fixed-host DELETE to
the exact numeric order ID, use non-waiting shared request admission, disable
redirects/retries and discard private error bodies. A scoped cancellation receipt
still leaves UNKNOWN until authoritative order/fill recovery; every uncertain
outcome retains funds. Process death and competing callers cannot trigger resends.
Cancellation does not open exposure and does not require a fresh cash snapshot.
The mandatory production gate still owns stage and original-order scope approval;
neither an adapter nor this coordinator grants authority or adds a live CLI.

Current official DELETE /orders/{id} schema/statuses were read from public API
documentation (SSM 694ce411-ad7d-4e09-adb7-9ff66e33da4c), without an order endpoint
call. HTTP 409/503 and all other uncertain results require scoped recovery.

Verification: 1,967 tests PASS; strict mypy on 211 files, Ruff, secret/config/
mapping checks, frozen replay, offline build and clean installed-wheel smoke PASS.
Twenty-two new cases cover acknowledged/partial orders, one concurrent sender,
pre/post-claim denial, fill race, process death, incorrect receipt identity,
oversized/malformed/HTTP/timeout responses, budget/scope/authorization boundaries
and private-body suppression. Live startup and connected lifecycle acceptance
remain unfinished. No live cancellation, order or infrastructure action occurred.

Post-integration: PR #31 merged a8c2fc2 after both exact b509e08 CI checks passed
(36966266779 and 36966282933).

## MICRO-EXEC-CANARY-STARTUP — 2026-10-02

Wire durable startup recovery to a new read-only `probe-startup --state PATH`
command. Convert interrupted sends/cancellations to uncertainty before network
reads. Previously open orders need fresh scoped lifecycle recovery after downtime.
Stop on missing identities, failed recovery or unused reservations; never resend
or silently release holds. Only then collect repeated economic/account views and
persist a new linked purchase-budget proof in the same private database.

Require a newly committed account revision, matching returned revision, unchanged
intent journal, complete stable linked proof and capture age between zero and
five seconds at return. An old successful proof cannot compensate for a failed
new observation. Account contents and private exception messages stay out of the
public report. Success establishes the narrow linked cash budget, not complete
live authority; model, mappings, source freshness, portfolio risk, kill switch,
stage controls and connected operating acceptance remain required.

Verification: 1,980 tests PASS; strict mypy on 213 files, Ruff, secret/config/
mapping checks and frozen replay PASS; coverage 95.71%. Offline build and clean
installed-wheel smoke PASS. Thirteen new cases cover fresh flat proof, new
revisions, stale/future capture, changed economic history, old proof rejection,
private errors, journal races, unused holds, lost identities, open-order downtime,
cancel recovery ordering and read-only CLI exit codes. Remote startup acceptance
is pending. No order, cancellation or infrastructure request was made.

Post-integration: PR #32 merged a8b1e75 after both exact 7d88e47 CI checks passed
(36967045568 and 36967262397). That immutable artifact was uploaded to the existing
private archive and staged on the existing server; manifest, configuration and
frozen replay passed. The read-only startup check failed closed with
`startup_recovery_or_account_unavailable`, fresh linked account false, zero
recovered orders and no submission authority (SSM
f5facc60-468d-40da-a37f-d75753c53ba1, exit 2). Active capture was not switched.

## MICRO-EXEC-CANARY-FINANCIAL-RECHECK — 2026-10-02

Bind the first-canary order's execution exchange ID to its actual normalized
Susquehanna quote, closing an identity gap in the planner. Keep the exact applied
financial inputs in the immutable in-memory plan; restart cannot reuse it as send
authority. A composed gate requires an explicit stage/approval callback and
rechecks the current kill switch and exact required source evidence before and
after the dispatch claim. Reevaluate the frozen financial policy at actual send
time without adding duplicate persistence observations or changing the command.
Unrelated market updates are allowed. Changed, disconnected or expired required
quotes need a new plan. Existing dispatch account/CAS checks and uncertainty holds
remain in force. No CLI or production strategy approval is added.

Verification: `uv run --offline python scripts/check.py` PASS: 2,019 tests, strict
mypy on 215 files, Ruff, secret/config/mapping checks and frozen replay; coverage
95.73%. Offline build and clean installed-wheel smoke PASS. Thirty-eight new gate
cases and one planner case cover source changes on all three venues, reused IDs,
post-claim kill/stage changes, non-boolean controls, source expiry while the account
is fresh, exact plan/model/command provenance binding and one simulated send.
Two existing retention tests failed because they used current file timestamps
against a fixed historical clock; fixed receipt timestamps make them deterministic.
An initial new test used incorrect timestamp field names; corrected before the
passing full gate. No live order or cancellation was sent.

Remaining: reviewed production stage/model/mapping authority, continuous full-market
capture, fresh actual account and book evidence, connected shadow acceptance and
traded-account planning. The gate's mandatory callback is not an authentication
mechanism or completed operating-stage implementation. Remote CI pending.

Post-integration: PR #33 merged eda4016 after both exact 8de5872 CI checks passed
(37042812040 and 37042854186). Repeated subsequent AWS MCP run_script calls failed
at tool lookup with `Unknown tool`; no new command was launched and no new account
or feed acceptance is claimed. Last completed startup check remains failed closed.
Next implementation: resolve never-sent reservations safely, then wire the
production trading loop and reviewed operating/model/mapping controls.

## MICRO-EXEC-UNSENT-RESOLUTION — 2026-10-02

Add a dedicated durable never-sent abandonment event. It can only close the exact
RISK_APPROVED reservation under the same write lock/CAS as the send claim. A claim
that wins the race prevents release. Replay proves the distinction from ordinary
REJECTED orders, which still retain their full holds. Release both notional and
fee reserve only for this proven local withdrawal. Preserve all commands, source
history and used idempotency keys. Require a fresh account proof containing that
history before another first-order plan; previously sent/traded orders remain
outside the first-order planner's scope.

Compose the first-plan financial gate with one dispatch attempt. Pre-claim failure
can explicitly withdraw the unchanged reservation; changed/claimed/uncertain
records retain funds and require recovery. An unreadable journal never releases
cash. Process death still leaves the durable claim for startup recovery. There is
no permissive default authority gate, live CLI, automatic resend or strategy
promotion. Startup still refuses unresolved unused reservations until this explicit
resolution has occurred. Older releases fail closed on the new event kind;
existing journals remain readable by the new release. Do not downgrade a writer
over new records or delete history to make an older release accept them.

Verification: shared full check PASS: 2,046 tests, strict mypy on 218 files, Ruff,
secret/config/mapping checks and frozen replay; coverage 95.77%. Offline build and
fresh installed-wheel smoke PASS. Twenty-seven new cases cover claim/release races,
restart, old rejection holds, false abandonment markers, new account startup,
pre/post-claim control changes, receipt/timeout uncertainty, process death,
unreadable journal, replacement planning and preservation of idempotency keys.
New fixtures initially mixed tournament IDs and reused a timestamp for a changed
account snapshot; corrected without weakening either invariant. Remote CI pending.

Remaining: production operating/model/mapping authority and feed/account wiring,
actual fresh remote proof, complete capture and connected shadow acceptance,
post-trade portfolio planning. No live order/cancellation or new AWS resource was
created. AWS connector tool lookup still fails; no new server probe was launched.

Post-integration: PR #34 merged c40c511 after both exact f035d90 CI checks passed
(37050384506 and 37050419951). Continuous production orchestration, actual fresh
account/books, approved live strategy/mappings and connected acceptance remain
incomplete. No live orders or cancellations were sent.

## MICRO-EXEC-CANARY-RUNTIME — 2026-10-02

Add bounded asynchronous first-order orchestration. Each cycle refreshes the
linked account proof, binds actual cash and first-run limits, evaluates current
canonical sources and records the decision before reserving/sending. Default
shadow mode cannot reserve or invoke a send factory. Live operation requires
explicit stage authority and a transport factory whose final authorization edge
rechecks sources, controls, deadline, account revision/freshness and journal state.
Polling unchanged source evidence does not accumulate persistence confirmations.
Blocking account/dispatch I/O runs outside the WebSocket event loop. Claimed or
traded accounts enter recovery/monitoring only; unresolved reservations halt.

Verification: full local check PASS: 2,068 tests, strict mypy on 220 files, Ruff,
secret/config/mapping checks and frozen replay; coverage 95.71%. Offline build and
clean installed-wheel smoke PASS. Twenty-two new cases cover actual read-only
startup, default shadow boundaries, distinct source persistence, one simulated
send, final-edge account/source/deadline changes, failed audit recording, missing
account proof, invalid controls and feed-loop responsiveness during slow reads.
Test field/type errors were corrected before the passing full gate. No live order
or cancellation was sent. Remote CI pending.

Remaining: production feed/candidate/recorder/transport wiring, reviewed operating
and model/mapping authority, fresh actual server account/books, complete capture,
connected shadow acceptance and post-trade portfolio planning. Halt preserves
existing order holds; automatic cancellation on halt is not connected. Last AWS
startup probe remains failed; connector tool lookup prevents another server check.

Post-integration: PR #35 merged 6c6ebc4 after both exact ce79165 CI runs passed
(37057283669 and 37057317900), including dependency audit and clean-wheel smoke.
AWS MCP lookup failed again before any API execution. Plugin-management discovery
returned no available AWS repair option; no replacement connection, authentication
or server check is claimed. Next: durable decision recording and production input
wiring. No live order/cancellation or infrastructure deployment occurred.

## MICRO-EXEC-DECISION-RECORDING — 2026-10-02

Add exact typed decision serialization/replay and a private, bounded SQLite
decision journal. Persist source/receipt clocks, canonical books, financial policy,
account/timing state, the complete decision and configuration/mapping/model hashes.
Pin the code revision and reject schema drift or changed replay results. Duplicate
JSON fields, floats in financial data, extra/missing fields and malformed provenance
fail closed. Stored payloads cannot select a Python type or import. Hash chaining
and SQLite integrity checks detect corruption; they do not authenticate approvals.

Connect the journal's recorder callback to the runtime in integration tests. Save
before reservation and run the blocking write outside the feed event loop. Keep
only the evaluated market's streams; an unrelated book changes neither its
decision nor its saved evidence. FULL-synchronous WAL, restrictive file permissions,
record/byte limits and verified new-file backups protect private account evidence.
Restart and backup replay every calculation with the pinned engine. Appends verify
the full chain and replay the tail rather than all previous financial decisions.

Verification: full local gate PASS: 2,095 tests, strict mypy on 223 files, Ruff,
secret/config/mapping checks and frozen replay; coverage 95.50%. Offline build and
clean installed-wheel smoke PASS. Twenty-seven new cases cover exact proposal and
rejection replay, fresh-process restart, backup, corruption, false decisions,
invalid schema/provenance, capacity, time regression, runtime recording, database
failure and interruption immediately before/after commit. Initial fixtures used
unsupported helper arguments and did not close test database connections; fixed
before the passing gate. Remote CI pending.

Remaining: production feed/candidate/transport connection, reviewed operating and
model/mapping controls, actual fresh remote account/books and connected shadow
acceptance. The private journal is not added to public S3 capture archives; rotation
and long-run performance acceptance remain future operating work. Old engine
journals require the old revision for replay. No live order, cancellation or AWS
deployment occurred, and no new server probe is claimed.

Post-integration: PR #36 merged cc9f09d after both exact 348d6c4 CI runs passed
(37058848661 and 37058885534). The AWS documentation tool also returned an unknown
tool lookup error before contacting AWS. The official Toolkit troubleshooting
guide has no matching error; no speculative authentication/configuration change
was made. An attempted browser fallback found the Ali Chrome profile; browser
actions paused after the user said it was the wrong profile. No AWS Console action
or new server command was completed. Continue production inputs independently.

## MICRO-DATA-ACCOUNT-BUDGET-AND-BULK-PRICES — 2026-10-02

Share the Susquehanna rolling read budget across all credentials in the process,
matching the current account-wide limit. Market reads stop at 64 requests per
minute, leaving 16 slots beneath the conservative 80-request total for account
reconciliation. Release the lock before waiting; final send gates can promptly
refuse capacity and account reads can use headroom. Test workers use isolated
budget instances so tests do not accidentally share rolling-window state.

Add strictly scoped bulk discovery prices and `probe-competition --prices`.
Read up to 100 exchange IDs per request with explicit tournament identity, exact
Decimal parsing, complete requested coverage and catalog identity checks. Reject
missing IDs, changed option/market identities and inconsistent spreads. Bulk
prices never provide execution depth, engine freshness or mapping authority.

Verification: full local gate PASS, 2,121 tests; Ruff and strict mypy on 225 files;
coverage 95.53%; frozen replay unchanged. Offline build PASS. Initial offline
clean-wheel dependency installation lacked cached cffi; subsequent locked online
installation and clean installed-wheel smoke PASS. Current remote CI pending.

AWS login renewed with direct user browser participation; CLI identity verified.
Existing worker endpoint diagnostics returned in approximately 130–220 ms. Staged
7d88e47 startup command 4f863db0-e59a-4f6f-93aa-4dc1ec93a25a verified fresh linked
account budget. Staged 4c85a34 feed command 80b2b161-3794-48df-be0c-75d63fd1628f
completed 180 seconds with all 237 books initialized and topics subscribed across
10 sockets, no reported faults, and zero updates. This replaces the earlier
startup timeout evidence; it does not prove sustained feed/reconnect acceptance.

Review: implementor self-review; no MACRO readiness claimed. Remaining: durable
whole-market production capture and reconnection, reference integration, approved
model/mapping controls, traded-portfolio planning and connected operating/shadow/
canary acceptance. No order, cancellation or infrastructure deployment occurred.

Post-integration: PR #37 merged 4c8e13f after both exact 56fce14 CI runs passed
(37064615643, 37064796297), including dependency audit and installed-wheel smoke.

## MICRO-DATA-COMPETITION-RECONNECT-AND-SOURCE-CAPTURE — 2026-10-02

Add explicitly selected continuous whole-market service, bounded to one day.
Reconnect each failed socket shard independently with bounded backoff. Reset
only that shard's topic revisions, invalidate its books and resnapshot before
reuse. Share token renewal under a lock and rotate connections before expiry.
Schedule quiet-book reconciliation every 120 seconds subject to the hard shared
budget; this does not guarantee every market completes reconciliation in two
minutes. Fresh candidate depth remains required before any execution.

Persist received sanitized REST/batch/control evidence before book application.
Record connection boundaries and stop all shards on recording failure rather
than treating storage failure as a venue retry. Source schema 2 retains exact
venue market identities for all markets, including those without canonical
election metadata. Existing schema-1 source journals remain readable. Rotate
private source segments without dropping sockets, pin code/tournament/registry
provenance before first input, verify completed chains and retain crash prefixes.
Disk reserve and segment limits fail closed; no historical server completeness
or canonical replay integration is claimed.

Verification: full local gate PASS, 2,141 tests; Ruff, strict mypy on 227 files,
coverage 95.44%, frozen replay unchanged. Offline build and clean installed-wheel
smoke PASS. New tests cover reconnect/bootstrap, shared token renewal, input
commit before application, recording failure, identity-only market preservation,
private rotation across 1,001 inputs, crash-prefix restart, disk pressure and
provenance pinning. Initial fixture used a synthetic nonnumeric market ID and
type-check failures were corrected before the passing gate. No MACRO readiness,
live order, cancellation or production activation is claimed; remote CI pending.

Remaining: connect whole-market source/canonical archives and references to the
decision runtime, mapping/model authority, traded-account planning and sustained
operating/shadow/canary acceptance. Current source-only CLI preserves received
evidence but does not replace the deployed canonical capture/maintenance service.

Post-integration: PR #38 merged 7ff41cd after both exact 9a9b82d CI runs passed
(37069323049, 37069354538). Its private source-only release bundle was uploaded
to the existing archive bucket; it was not activated on the worker.

## MICRO-DATA-COMPETITION-CANONICAL-CAPTURE — 2026-10-02

Connect the full Susquehanna catalog to the existing paired source/canonical
archive path through `capture-live --whole-competition --continuous`. Selected
Kalshi/Polymarket references remain explicit and limited to the existing four
contract loader. Preserve source evidence for contracts without canonical dates.
One bounded queue and canonical writer publish immutable state only after durable
canonical writes. Recording failures and queue overload latch the fault callback
before control returns; shutdown clears published state. Rotate while sockets
stay open and seed genuine source timestamps. Source-only tails retain their
records through a blocked evaluation of the known reference markets.

Pin code revision, registry digest, tournament and reference selection in strict
schema-2 archive context; schema-1 archives remain supported. Archive restoration
reproduces canonical replay with the saved policy and provenance. Drain in-flight
REST callbacks and reference source writes before shutdown can finish a segment.
Candidate generation runs off the feed event loop; financial evaluation uses the
clock after candidate I/O completes. Repeated receipt of the same engine capture
does not manufacture another persistence observation.

Verification: full local gate PASS, 2,163 tests, Ruff, strict mypy on 229 files,
coverage 95.41%, frozen replay unchanged. Offline build and clean installed-wheel
smoke PASS. Regression tests cover publication after durability, scoped source
preservation, rotation, overload, source faults, cancellation draining, exact
archive restore, repeated receipts and completion-time financial evaluation.
An initial test assertion used the wrong request field and a typing assertion was
added before the passing gate. No live order, cancellation or production switch.

Existing-worker read-only Kalshi probe df3627c1-5371-4718-96a1-a8fb264141c7 received
two market snapshots under one subscription, both with server sending clocks.
No updates arrived during the 25-second interval; cross-market delta sequencing
and sustained reference multiplex acceptance remain unproved. Current capture
integration is locally verified; production dependencies, approved mappings/model,
traded-portfolio planning and required operating/shadow/canary acceptance remain.

Post-integration: PR #39 merged 56363df after exact bf2b05b CI runs 37072293921
and 37072319786 passed. Immutable release manifest/archive checksum verified on
the worker. Initial staging selected a root-private uv interpreter; repair selected
the existing public /opt/susqali interpreter and unprivileged CLI/import/replay
checks passed (506a4a40-e59d-4bf0-a32e-2aafb3975375). No active release switch.

Read-only 600-second connected test 41e1baef-ab66-4b04-9d54-c1d5281face1 stopped
early with a generic validation failure. Four completed segments and one retained
prefix have valid source/canonical chains; the incomplete 5,387-event segment
replayed with 5,280 decisions. Prior capture service was automatically restored
and verified active. This is failed acceptance, not readiness. A diagnostic repeat
9d4c8d42-533a-4c94-a336-e8891c8754f5 prints only fixed error classifications and
code locations, while retaining private prefixes and restoring the old service.

## MICRO-DATA-KALSHI-SHARED-SUBSCRIPTIONS — 2026-10-02

Add a read-only subscription adapter for at most 50 reference tickers per socket.
Validate a subscription-wide SID/sequence before routing independent full books.
Require each market's initial snapshot; interleaved updates cannot mix depth or
create per-market sequence gaps. Any cursor, scope or book fault invalidates the
entire shard and reconnects from new snapshots. Raw source messages commit before
application and preserve actual subscription cursors. Publish full derived books
as canonical snapshots without inventing contiguous per-market cursors.

Wire explicit reference selections in whole-competition capture to shared Kalshi
subscriptions. Keep the existing single-market CLI and capture loader scope.
Recovery is bounded in probes; continuous mode retries within its duration.
Recording failure escapes retries and invalidates all reference markets.

Verification: 2,182 tests, Ruff, strict mypy on 233 files, coverage 95.40%, frozen
replay, offline build and clean installed-wheel smoke PASS. Tests cover independent
interleaved depth, global gaps/duplicates, SID/identity changes, missing snapshots,
source-before-publication, recording failure, malformed controls, scoped requests
and bounded recovery. Official multiple-market subscription/get_snapshot semantics
rechecked at https://docs.kalshi.com/websockets/orderbook-updates on 2026-10-02.
Current worker evidence proves shared initial snapshots only, not live interleaved
delta acceptance. No reference execution, mapping approval or live readiness.

## 2026-10-04 — MICRO-DATA-CAPTURE-WRITER-THROUGHPUT

The existing-worker diagnostic 9d4c8d42-533a-4c94-a336-e8891c8754f5
identified competition_capture_writer_overloaded. Periodic evaluation performed
hundreds of separate FULL-synchronous SQLite transactions and archive verification
paused the canonical writer. Prior acceptance remains failed.

Batch each periodic evaluation and each quote/evaluation pair into a bounded
atomic transaction while preserving per-event ordering and checksum chains.
Finalize immutable rotated segments independently through a bounded queue of two
pending segments. Recording or archive backlog still halts capture immediately;
canonical input queues and freshness semantics remain unchanged.

Verification: 2,189 tests, Ruff, strict mypy on 233 files, coverage 95.37%, frozen
replay and clean installed-wheel smoke PASS. Added transaction rollback, checksum
equivalence, 233-market single-commit and publication-during-archive tests.
Remote throughput acceptance remains pending. AWS login renewed with user
participation and project identity verified; no order or cancellation sent.

Follow-up acceptance cdcf5924-4d7b-4de0-a0b7-67326c044a19 still overflowed during
mass invalidation. Original service restored; two preserved canonical/source
prefixes verified (c7ce8a68-27c6-45cc-b069-80eca0380b21). Size the canonical queue
for four events per watched market plus reference scope, minimum 256 / maximum
1024; fixed 256 slots could not absorb tournament-wide faults. Add a two-burst
237-market regression. Source clocks and the hard overload gate are preserved.
Correct the existing join-limit test to assert 1..4 outstanding joins; requiring
exactly four simultaneous joins depended on thread scheduling and failed one CI
run despite the bound holding. Updated connected acceptance and CI remain pending.

## 2026-10-04 — MICRO-EXEC-CONNECTED-FEED-SUPERVISION

Bind durable canonical publication and capture fault callbacks to the first-order
controller through a thread-safe fault latch. Recording faults, operator kill
errors and shutdown clear state permanently for that session; late callbacks
cannot restore authority. Feed failure cancels the controller, and controller
completion halts and drains feeds. Account, candidate, audit and send operations
are shielded and drained before cancellation completes so their worker threads
cannot outlive the controller session.

Verification: 2,199 tests, Ruff, strict mypy on 235 files, coverage 95.39%, frozen
replay and clean installed-wheel smoke PASS. Tests exercise actual shadow account/
finance/audit integration without reservations, permanent fault latch, operator
failures, normal shutdown, feed failure and in-flight account write draining.
Production candidate/model/mapping/operating authorities and CLI remain pending;
this supervisor does not grant submission authority. No live order sent.

Capture PR #41 exact 5ed3c0b both CI runs passed (37230996302, 37230998996), merged
fe8931d. Corrected worker acceptance 0a646443-bfc8-422d-b9d5-0fc983b6043e is still
running; interim stored counts show 9,191 canonical events, 4,129 source records
and two completed segments. Interim progress is not acceptance.

Release integrity correction: worker command 0a646443-bfc8-422d-b9d5-0fc983b6043e
failed with old writer line numbers. Inspecting the packaged wheel proved it still
contained 3fe5538 source: wheel_smoke verifies existing dist and does not build it.
The 5ed3c0b-labelled bundle did not test 5ed3c0b and must not establish provenance
or acceptance. Earlier clean-wheel claims for burst and supervisor changes were
checks of the prior wheel. Rebuild before smoke; compare all packaged Python and
py.typed files with current sources before smoke and with the pinned Git revision
before immutable packaging. Reject stale, missing and extra source files. Rebuilt
a48626a bundle now passes pinned-source equality; remote acceptance still pending.

Rebuilt source-matched wheel smoke and full local gate PASS: 2,204 tests, strict
mypy on 236 files, 95.39% coverage, Ruff, secret scan and deterministic replay.
Remote staging ff1c71a0-1c4a-450f-be57-605d0a9df955 passed for a48626a; corrected
acceptance 3a6942fe-b904-4dfa-abde-4835a2890db1 running, no orders.

Source-matched a48626a acceptance 3a6942fe-b904-4dfa-abde-4835a2890db1 failed
with writer overflow from ticks; larger bounded burst capacity did not resolve
sustained contention. Separate the single canonical writer and single immutable
archive verifier from the default executor used by slow network reads. Regression
occupies the entire default executor and requires both durable publication and
archive completion to progress before releasing it. Full gate: 2,205 tests,
strict mypy on 236 files, 95.39% coverage, replay and rebuilt source-matched wheel
smoke PASS. Connected acceptance remains pending; no live requests sent.

PR #42 exact 22efac9 passed both CI runs (37232514743, 37232517171) and merged
075414d. Source-matched immutable release 22efac9 staging
5cd9944a-7b19-427a-9cd0-56c8fe369a6b passed. Ten-minute whole-competition shadow
acceptance ef3b1d49-981d-4909-8dd3-0443334dcdd3 is running with automatic restoration
of the original capture service. No active release switch or live order submitted.

## 2026-10-05 — Connected capture acceptance follow-up

AWS identity was verified for project 489597129683. Source-matched dedicated-worker
acceptance ef3b1d49-981d-4909-8dd3-0443334dcdd3 reached terminal Failed with
competition_capture_writer_overloaded during shard invalidation. Dedicated
executors alone did not establish remote throughput acceptance. No order or
cancellation endpoint was called, and the active release was not switched.
The command included restoration of the original capture service; a fresh
independent restoration check is still required.

Prepared a bounded 180-second shadow timing diagnostic for canonical queue
depth and rotation/source/archive operation counts and durations. The AWS
session expired before SendCommand succeeded, so this diagnostic has no
remote command handle and must not be reported as running. Renewing login
through the previously authorized Ali browser profile requires user participation.
Production capture and live authority remain disabled.

## 2026-10-05 — MICRO-DATA-CANONICAL-TRANSITIONS

AWS login completed through the Ali browser profile and project identity was
verified. Timing command f7a9db24-3fd8-44ce-89b9-f94cf057d642 completed Success:
180 seconds, 237 subscriptions, 132 initialized markets, 6 segments, 19,504
canonical events and 7,257 raw records. Queue peaked at 581; repeated invalidations
occupied 111.292 seconds. This short diagnostic did not initialize all markets
and is not full shadow acceptance. Archive restore/service verification is running
as 777679f3-ac4b-4016-8d4b-ece4c3936e99.

Changed storage/live.py, app/capture_rotation.py and app/competition_connected.py:
batch rotation seed commits, keep the old writer target on seed failure, and
coalesce repeated stale hints until a new quote while retaining all raw messages.
Targeted integration gate: 34 tests PASS, including 233/699 quote rotation bounds,
exact batched event/hash-chain equivalence, rollback/cursor failure, source clocks,
and 800 raw hints with exactly two recovery/disconnect transitions. Rebuilt wheel
source identity and clean installed replay/repeated-process/live-rejection smoke
PASS. Full gate and exact-release connected acceptance remain pending. A local
233-market rotation check improved from 0.1905 to 0.0124 seconds; this does not
establish AWS throughput acceptance. No order or cancellation sent.

Full local gate PASS: 2,212 tests in 43.89 seconds, 95.40% coverage, strict mypy
on 236 source files, Ruff, secret scan and foundation replay. Clean installed
source-matched wheel smoke PASS. Remote CI and updated release acceptance pending.

Six-segment actual-worker archive restoration PASS (777679f3-ac4b-4016-8d4b-ece4c3936e99):
19,504 canonical events and 7,257 source records, exact chains, original capture
service active. Source-matched immutable 5e6ba68 staging PASS as
b3f63fde-d3a1-47a6-8c42-d71cc98ea546. PR #43 opened; exact-head CI queued.

Ten-minute source-matched 5e6ba68 capture acceptance running as
994243c1-b6bf-4bd3-8c2d-6ce646e5e285; no active release switch or orders.
Separate Kalshi-only diagnostic e34f6c04-a8d2-45b2-b4cc-c148c2dccdbb tests documented
get_snapshot refresh and actual control/cursor semantics on two public reference
books. It does not consume the shared Susquehanna read budget or add order channels.

Kalshi refresh diagnostic e34f6c04-a8d2-45b2-b4cc-c148c2dccdbb PASS: two
get_snapshot requests produced four additional snapshots on the same SID, with
consecutive subscription sequence 1..6 and fresh actual sending_ts_ms. No OK
control frame occurred in this test. Refreshed snapshots carry integer request
id; the current raw-source allowlist rejects that field. Production refresh
requires strict request-id validation, persisted raw snapshots and timeout/gap
tests. No receipt-time freshness substitution or trading authority is permitted.
Official orderbook documentation rechecked: supports get_snapshot without changing
subscriptions (https://docs.kalshi.com/websockets/orderbook-updates).

## 2026-10-05 — MICRO-DATA-KALSHI-PERIODIC-SNAPSHOT

Fresh official Kalshi orderbook and WebSocket documentation plus actual probe
e34f6c04-a8d2-45b2-b4cc-c148c2dccdbb verified get_snapshot on an existing SID:
two refresh requests produced four additional snapshots, continuous sequence
1..6, actual new sending_ts_ms and integer request ids. No OK control frame
was observed. Add bounded three-second periodic snapshot requests to the shared
adapter, with one request pending at a time and a two-second response deadline.
Validate response request id, ticker scope, subscription cursor and original market
identity. Partial, late, duplicate, wrong-id and gap responses invalidate the
subscription before reconnect; unsupported control frames still fail closed.

Parser and raw-source allowlist retain strictly bounded integer ids only on
snapshots. Every accepted refresh frame commits before quote publication; source
clocks remain venue-provided. A response without sending time remains degraded.
Changed adapters/kalshi/multi_stream.py, adapters/kalshi/orderbook.py,
storage/source.py and matching contract/integration tests. Full gate PASS:
2,237 tests in 42.95 seconds, coverage 95.42%, strict mypy on 236 files, Ruff,
secret scan and deterministic replay. Rebuilt source-matched wheel and clean
installed replay/repeated-process/live-rejection smoke PASS. Production refresh
acceptance and CI are pending; no order or cancellation called.

Source-matched capture 5e6ba68 command 994243c1-b6bf-4bd3-8c2d-6ce646e5e285
completed Success without writer overflow: 600 seconds, 237 subscriptions,
219 initialized markets, 21 completed segments, 99,863 canonical events and
25,604 raw records. Four heartbeat failures and one schema/identity fault remain;
initialization_complete and shadow_ready are false. Throughput completion is
proved; full shadow acceptance is not. Old service restoration and archives
require a fresh independent check. PR #44 is based on PR #43 to isolate the
quiet-reference change. No release activated or orders called.

Actual staged 06b0db4 reference refresh acceptance PASS
(a704508a-9fb8-4d27-ba99-d444a1af1662): 30 seconds, two markets, one
connection, zero failures, 20 snapshots including 18 requested refreshes,
20 fresh quotes, exact 40 canonical events and 20 verified source records.
Original capture service active at test start. Immutable stage
9ea8bd00-8d0c-46ce-930b-f2fad78bc942 PASS. This proves the two-market
refresh adapter, not full-market shadow or trading acceptance. CI runs for
PR #43 ended before any steps; terminal runs were retried. Archive restoration
of the 21-segment ten-minute capture is running as
758c4b83-13b3-4d55-acd8-9f8277b7beff. No release activation or orders.

## 2026-10-05 — MICRO-DATA-TRANSPORT-ACKNOWLEDGEMENTS

Separate socket receipt/ACK handling from ordered durable market processing.
Bound each shard queue to 256 frames and 1 MiB raw bytes, retain actual receipt
clocks, require durable source commits before book publication, and wait for
already-received broadcasts before REST snapshot publication/replay. Drain accepted
raw data before disconnect on cancellation; pending unprocessed data prevents
a healthy run claim. Overflow retains the accepted prefix and overflow frame
and invalidates the shard. Storage failure still halts the entire capture.

Changed adapters/susq/competition_stream.py and its integration regressions.
Targeted gate: 41 tests PASS, including ACKs during blocked writes, REST ordering,
cancellation drain, count/byte overflow and existing source-failure/gap tests.
Full gate: 2,241 tests PASS in 44.46 seconds, 95.46% coverage, strict mypy on
236 files, Ruff, secret boundaries, mapping audit and frozen foundation replay.
Actual-worker acceptance and required CI remain pending. No orders or active
release switch.

Rebuilt source-matched wheel and clean installed replay/repeated-process/live
rejection smoke PASS. PR #45 opened against PR #44 to isolate transport scope.
Immutable b0300ea staging PASS (97d8584f-3382-4a4b-b3d1-230c7879de79);
active worker unchanged. Await completion of ongoing archive verification before
the next isolated full-market capture acceptance to avoid competing disk/CPU load.

Archive command 758c4b83-13b3-4d55-acd8-9f8277b7beff terminal TimedOut
at its 600-second deadline. Independent check 2e4f1208-5c35-4719-817c-8befdace5a5e
found 12 proof archives/restore directories and original capture active. File
counts do not prove complete restoration. Resume command
11513245-e776-4a72-b5dd-f1bfc590bc41 reuses existing immutable archives,
restores into separate new directories, creates only missing proofs and verifies
all 21 paired chains; deadline 1,800 seconds. No existing data deleted/overwritten.
Full restore and subsequent isolated b0300ea capture acceptance remain pending.

Full 21-segment archive restoration PASS
(11513245-e776-4a72-b5dd-f1bfc590bc41): exact 99,863 canonical events and
25,604 source records, original capture active. Saved-data diagnostics:
537aa182-ee44-428e-93b9-d54e82ae9d8a parsed 641 REST details with zero
schema/registry-title/id faults; b735dee9-4fd1-40e7-a890-4e33a8c38868 applied
23,959 saved batches with the production Decimal parser and zero transition
faults. These are semantic diagnostics, not full capture replay or proof that
the runtime bootstrap fault is resolved. Earlier diagnostic d4012728 used
float conversion and is invalid as venue evidence. Zero venue requests made.

## 2026-10-05 — MICRO-DATA-COMPETITION-REFERENCE-SCOPE

Whole-competition capture now accepts explicit reference selections up to 224;
pilot capture/rule probes retain the four-market default. Registry auditing,
direct-party exclusions, canonical dates and identity checks remain mandatory.
Locally load all 220 currently eligible identities together; four chamber-control
entries still need fresh metadata validation and are not silently synthesized.
Shared-feed regression runs five Kalshi groups (50/50/50/50/20) and 220 public
Polymarket stream tasks, retaining every selected ID in archive provenance.
Permanent failed market IDs are now separately reported for targeted repair.
No new endpoint semantics, mapping approval, model authority or risk limits.

Targeted 66 tests PASS before the additional six-market CLI case. Full gate:
2,250 tests PASS in 49.64 seconds, 95.45% coverage, strict mypy on 236 files,
Ruff, secrets and frozen replay. Rebuilt source-matched clean installed-wheel
smoke PASS. Full external reference acceptance remains pending; mocked stream
coverage does not establish network performance or freshness. Source-matched
b0300ea reader acceptance is running as 3db46453-e6d8-434e-9b0d-3ba4c48337b6,
600 seconds with one reference and automatic original-service restoration.

PR #43 exact 5e6ba68 both required CI runs PASS; merged with preserved history
as 3361f68ade0a965eb9daa1ca3207f9a68f20b7bd. PR #44 retargeted to main
without changing source revision. PR #46 exact b300757 both CI runs PASS
(37378170655, 37378153890); immutable staging 5b9b0082-15af-49c8-b92a-f394491f843d
PASS, active worker unchanged. PR #44/#45 checks still completing; no bypass.
Reader worker acceptance remains running as 3db46453-e6d8-434e-9b0d-3ba4c48337b6.

PR #44, #45 and #46 both required exact-head CI checks PASS; merged in dependency
order with preserved history as 4093ca67, 80b4ad14 and e9651261 respectively.
Reader acceptance 3db46453-e6d8-434e-9b0d-3ba4c48337b6 terminal Success
means capture completion, not full shadow acceptance: 600 seconds, 237 subscribed,
199 initialized, one reference, 21 segments, 94,406 canonical events and 25,737
source records. No heartbeat faults; all ten shards report unprocessed accepted
data at shutdown. Kalshi reconnect failures nine, Polymarket failures two.
Independent restoration a4b7f225-fd43-4095-bbb7-5b4895bb2b05 PASS: original
capture active and current release still 253148f. No live orders or activation.

## 2026-10-05 — MICRO-DATA-NORMAL-SHUTDOWN-DRAIN

At a normal observation deadline, stop subscription, receipt, REST refresh and
heartbeat tasks before draining the finite accepted broadcast watermark. Keep the
ordered processor and socket context alive for at most 30 additional seconds;
this allowance receives no new data. Only after every accepted broadcast is
durably recorded and applied may normal completion verify shard state. External
cancellation, protocol/storage failures and drain timeout retain the raw prefix
and fail closed without publishing further queued books. Existing source clocks,
queue bounds, endpoints and live authority stay unchanged.

Targeted integration gate: 43 tests PASS, including blocked source writes crossing
the observation deadline, bounded drain timeout, cancellation ordering, heartbeat
ACKs and overflow. Full local gate and actual worker acceptance pending.

Full local gate PASS: 2,252 tests in 51.06 seconds, 95.47% coverage, Ruff,
strict mypy on 236 files, secret boundaries, configuration/mapping audit and
frozen foundation replay. Worker acceptance and exact-head CI remain pending.

Rebuilt source-matched wheel/clean installed replay smoke PASS. Immutable
cd1459e staging efe43280-17ff-4e2c-b72a-4d1d436d1c67 PASS. PR #47 exact
cd1459e both CI runs 37380693567 and 37380669036 PASS; merged without bypass.
Full-reference acceptance ad683da6-7bf3-430c-9eb2-c4e17ecee56c terminal FAILED
with competition_capture_writer_overloaded. Scope: 237 contracts, 220 references;
no full shadow acceptance, no new launch authority. Do not reuse this terminal
handle or claim its failed capture as a verified archive.

Current official public pages for all four controls and all eight external
control legs retrieved successfully on 2026-10-05. Each Susquehanna freeform
description explicitly names November 3, 2026; title, chamber, party, tournament
and settlement metadata match the expected contract identities. External titles
and parties match; all eight external markets are active. Canonical control
identity/parser integration and live mapping authority remain pending. Public
metadata downloaded to private temporary files; no account data or credentials.

## 2026-10-05 — MICRO-DATA-KALSHI-OPTIONAL-SUBTITLE

Fresh control metadata revealed a real parser mismatch: current Kalshi responses
omit optional subtitle. Verified optional status against the current official
OpenAPI schema; accept absence as empty and reject present non-string values.
Identity/rule/time requirements are unchanged. Contract gate 22 tests PASS;
production parsers successfully read all four fresh Kalshi and four Polymarket
control responses. Full local gate pending.

Full-reference timing 00a9bf0f-f394-4897-bc76-2ff1cbb0f7c5 terminal Failed
with writer overload. First sample: 1,250 queue arrivals, 811 consumed, backlog
439; final sample: 2,412 arrivals, 1,388 consumed, backlog 1,024. 1,369
canonical commits cost 13.305 seconds; quote/invalidate calls cost 41.932
seconds including lock wait, and one archive finalization cost 36.8 seconds.
No authority or source-data weakening: the full-scope writer needs real throughput
improvement, not a larger queue or a claim that pilot acceptance proves scale.
Original service restoration after full acceptance failure independently PASS
(62efee21-de14-4dea-ba9f-00492b645a79); timing restoration remains to verify.

Optional-subtitle full gate PASS: 2,255 tests in 50.64 seconds, 95.48%
coverage, strict types/Ruff/secrets, config/mapping audit and frozen replay.
Timing diagnostic restoration independently verified by
46675309-9c90-4146-b5fe-ec5759ab1ebe: original capture active on 253148f.
PR #47 merged commit f843f64aa683c65da4482ad083d2f7b6e6dc7ffa.

## 2026-10-05 — MICRO-DATA-MIXED-DELIVERY-BATCHES

Full-scope timing proved the canonical queue cannot drain arrivals fast enough.
Collect up to 128 contiguous quote/invalidation deliveries in exact FIFO order;
ticks and stop remain ordering barriers. Commit quote/evaluation pairs and known
gap identities together in one FULL-synchronous transaction, then publish each
state transition in order. Rotation latest/identity/market state changes only
after the entire transaction commits. No source-clock, raw retention, capture
scope, queue-bound or live-authority changes. Existing single-quote/gap APIs
retain the same event IDs, timestamps and checksum chains. Gap sink cursors now
also remain unchanged on commit failure.

Targeted gate: 27 journal/capture tests PASS, including mixed individual/batch
checksum equality, source clocks, one-commit behavior, failed-gap rollback and
rotation-state atomicity. Full gate: 2,258 tests in 50.13 seconds, 95.47%
coverage, strict mypy on 236 files, Ruff, secret boundaries, config/mapping audit
and frozen replay. Added full 220-reference burst commit bound subsequently
PASS in the 13-test connected-capture suite, strict types/Ruff PASS. Actual
full-reference acceptance and new exact-head CI remain pending. PR #48 merged
after both required checks passed as 318fe05ef8234c156e2343845cb37a90d801084a.


## 2026-10-05 — MICRO-APP-PRODUCTION-ENTRY: connect the existing trading path

Implemented `run-bot`, shadow by default with explicit bounded execution. It
loads fresh selected venue rules, binds the existing connected feed to the
first-order controller, uses actual account cash and fixed user caps, records
private replayable decisions, and supplies the fixed-host order transport only
when execution is enabled. Session exit reconciles and cancels known open orders.
Added exact fractional execution recovery while preserving whole-share requests.

Focused integration exercises the actual account/financial/risk/intent controller
through a simulated order transport and proves unresolved claims remain held.
Fractional fills survive journal replay and accumulate independently of ambient
Decimal precision. Full local gate and remote shadow acceptance are in progress;
no live order has been sent. This milestone does not claim repeated trading of
a traded portfolio or full 224-reference acceptance. User-directed launch-first
priority is recorded as D100; optional research/architecture work is deferred.


Connected runner verification: both PR #50 CI runs passed; immutable a1935f0
installed successfully on the worker. Remote shadow command
66a22a06-df3e-4a00-afa3-37f748cf56fc failed acceptance: 9 account checks, zero
decisions and orders. Saved journals contained selected reference quotes but no
selected Susquehanna books. Original capture service was independently verified
active on 253148f. Repair bootstrap scheduling by retaining explicit catalog
order and placing selected execution markets first; retain the complete catalog
and all subscriptions. Full local and remote revalidation remain pending.


## 2026-10-05 — MICRO-APP-CONNECTED-ACCEPTANCE: selected trading path passes

Immutable ececbfe passed 2,269 tests, 95.28% aggregate coverage, static/secret/
configuration/replay checks, installed-wheel verification and both PR #52 CI
checks. The code is integrated as a70e875. Staging command
d5d1f248-45c9-4475-91ea-0a0efad5a59c verified its package manifest on the worker.
Connected shadow command 4a1789e6-3336-4048-90d6-e2b587c4abf7 passed: 12 fresh
account checks, 11 durable decisions, zero order attempts, and exact private
replay of all 11 decisions. The original capture worker was restored and
independently checked before the next stage.

The authorized one-share, one-attempt first live stage is running under command
f7823391-20d4-4aca-99e9-123c46d319f3, with fresh account/feed/risk gates and exit
recovery/cancellation. This is an in-progress operating stage, not a verified
fill or completion claim. Normal repeated trading and all 224 references are
still outside this bounded runner's acceptance.


First live-stage result: command f7823391-20d4-4aca-99e9-123c46d319f3
completed successfully with execution enabled: 19 fresh account checks, 18
replayable decisions, zero attempts, and orders_reconciled true. Thirteen
decisions rejected missing/stale quotes and five rejected excessive valuation
uncertainty. No live order or fill is verified. Original capture service was
independently confirmed active on 253148f by restoration check
21ae8aea-358f-46a6-ab2b-82ec358f916d. Feed timing diagnosis continues; no freshness
or financial thresholds were relaxed to force an order.


## 2026-10-05 — MICRO-APP-QUIET-REFERENCE: refresh the actual stale input

Four-contract shadow command a3c40160-d801-4048-a3c6-fa770584d3d7 passed operating
and exact replay checks: 11 account checks, nine decisions, zero attempts. Eight
decisions rejected stale/missing quotes; one rejected valuation uncertainty.
Original capture was restored. Public snapshot check
64be8bbb-0b07-48d1-8e4b-3348be7c322f confirmed active capture and an 899-ms-old
Polymarket snapshot timestamp.

Added optional periodic public snapshots using the existing recovery mechanism;
the production feed requests them every two seconds. Focused gate: 71 tests PASS,
including quiet-stream refresh with exact source-clock preservation. Full checks,
installed-wheel verification and remote operating acceptance remain pending.
No live order or fill is verified.

Full refresh gate PASS: 2,273 tests in 41.61 seconds, 95.28% coverage,
strict mypy on 238 source files, Ruff, secret boundaries, configuration/mapping
audit and frozen replay. Installed-wheel verification PASS.


Snapshot experiment outcome: command 8dfda1e8-2d85-455b-ba4d-a15c517998c3
completed with 11 account checks, seven replayable decisions and zero attempts;
all seven decisions rejected stale inputs. Both PR #53 CI checks passed, but
its source change was discarded and PR #53 closed because connected acceptance
showed no freshness benefit. Read-only age replay aed4f106-397a-4925-be27-46b3dfe1276f
found zero qualifying trades across 34 saved decisions at every tested reference
age bound. Source restored exactly to the previously accepted ececbfe path;
current production baseline is 2,269 tests, 95.28% coverage, not the discarded
trial's 2,273-test baseline. No live threshold was changed and no order was sent.


## 2026-10-05 — MICRO-APP-FIRST-LIVE-ACTIVE: accepted code is operating

Start command 8d875dc8-461d-43e5-8e90-5edbb6ffac6c succeeded. Independent progress
check d4c5feae-9958-4cd5-b896-db818eea25ab verified the first-stage unit active,
full collector temporarily inactive, 19 recorded decisions and 22 account
snapshots in the persistent runtime (including prior-session records). This
proves new live processing beyond the preceding 18-decision/19-check session.
The one-attempt allowance spans every bounded session through the same durable
journal. No live order is verified; normal repeated trading and all 224 mappings
remain unaccepted. Work is not marked fully complete on the basis of this
bounded operating stage.


## 2026-10-06 — MICRO-APP-REPEATED-TRADING: preserve actual portfolio state

The prior bounded operating unit completed all six ten-minute sessions with
218 account checks, 158 evaluations and zero attempts. Completion report
310f2e1e-e01d-47bf-8554-d19be48fa720 and current service check
c8d07132-8094-4f18-ab63-dfcb354dd879 verify the unit inactive and original
collector active. Aggregate retained records are 176 decisions and 250 account
snapshots, including earlier sessions. No live order or fill is verified.

The explicit --repeated-trading path retains actual linked cash, positions,
exact fractional holdings, cost basis and conservative fee holds. It waits for
terminal orders and a new account proof before replanning. The existing first
order default remains one attempt; shadow mode does not reserve or send.
Confirmed multiple fills, restart continuation, unknown-send blocking and
known-open-order management passed integration tests using durable stores.
Required held-market marks are bound and checked for freshness at submission.
Full local checks, installed-wheel verification, exact-release connected shadow
acceptance and continuous worker operation remain pending.

Full local gate PASS: 2,294 tests in 51.76 seconds, 95.26% coverage, strict
mypy on 241 files, Ruff, secret scan, public configuration and mapping audits,
and unchanged frozen replay. The account-to-finance bridge has 98% branch-aware
coverage. Source-matched wheel built; installed-wheel and worker checks pending.

Fresh installed-wheel smoke PASS and both PR #54 CI gates PASS for pinned
95d2671c7e4b77ec4c4b453d8cd5961e72d23d5d. Package source equality verified,
archive checksum 35179ffb86bc03f51511ec58a028538e0e50e1a64460f211270e7c60933df163.
Worker upload/staging did not complete because AWS reported an expired session.
Browser-control session was stopped on a restricted page; a native Terminal
window was opened for user-completed AWS browser sign-in in Ali. No worker
release or trading authority was changed by this staging attempt.


AWS authentication renewed with user participation. Pinned release 95d2671
staging command 4dc1a3a8-6510-4648-a996-2ba17d786c71 PASS. Connected repeated
shadow command 274f3ed4-963e-4206-a523-814724d6f305 PASS: 12 fresh account
checks, 10 decisions, zero attempts, exact replay of all 10 decisions. Five
decisions rejected stale/missing inputs, four rejected valuation uncertainty
and one waited on maker/taker policy. The original collector was restored by
the acceptance script. No live order lifecycle is verified.

The shadow-only trading unit was verified with systemd-analyze and installed
by command 8356b7b0-5ff0-4c63-8c17-6b476b4b4592. It pins the accepted artifact,
retains the private account journal across ten-minute sessions, uses SIGINT
for graceful stop, and conflicts with other credential-consuming feed workers.
Operating/restart acceptance remains in progress; no --execute flag is present.


## 2026-10-06 — MICRO-OPS-TRADING-SUPERVISION: verified worker restart

Shadow unit start 01146fd1-361c-421f-b05c-a69363b1c425 PASS. Review caught
that Conflicts alone does not order shutdown; added After for both competing
units so capture draining precedes trading startup. Verification/restart
a98bd8b2-0063-4d69-ac60-0fc0282026b2 PASS: all three saved decisions replayed
exactly after graceful stop, then the worker restarted. Independent progress
4b115594-801d-4b37-a0a1-f61708f33c7c verified active unprivileged shadow
operation, inactive original capture, five total recorded decisions and five
account snapshots across the restart. The service has no execution flag. This
proves process restart and retained recording, not an extended unattended soak
or a real filled-order restart.

Returning to the already authorized one-share/one-attempt canary on accepted
95d2671, retaining the existing /var/lib/susqali/live-ececbfe account journal.
A read-only guard requires zero prior intents before reusing the unused allowance.
The script stops the shadow unit, uses unique new log names, refreshes rules
each session and restores original capture on exit. Normal repeated live
authority and first actual fill acceptance are not claimed.

First-stage start d2c0c08b-60fc-4aa0-982d-86e28e74ee7f PASS. Guard verified
zero prior durable intent events; bounded first-stage unit active on 95d2671.
Shadow supervision stopped for the live stage. One whole share and one total
attempt remain the limits across all six sessions. No order/fill is yet verified.
Focused post-supervision regression: 49 tests PASS in 1.39 seconds, including
infra definition, repeated order lifecycle and final financial gates.

Independent live-stage progress bb751376-d68b-4f09-b2b5-dd2de6d783fe PASS:
first canary unit active; original collector and repeated shadow unit inactive;
178 total durable decisions and 254 account snapshots (176/250 preceded this
release), zero durable intent events. The current one-attempt allowance remains
unused. The new source is operating, but no actual submission or fill is claimed.

## MICRO-OPS-DASHBOARD-01 — Private activity dashboard and emergency stop

Date: 2026-10-06. Classification: MICRO. Status: PASS with stated limitations.

Completed: local loopback dashboard, 30-second SSM observer, orders/positions/cash,
recent decisions, recorded quote ages, private static snapshot fallback, and the
user-requested existing kill switch. Reader never initializes SQLite writer stores.
Account/intent divergence withholds available cash and preserves newer order state.
Files: operations/dashboard.py + dashboard.html, scripts/monitor_bot.py,
tests/integration/test_dashboard.py, infra/README.md, and project status/decision logs.

Validation: full scripts/check.py passed 2,311 tests with 95.08% coverage, Ruff,
mypy (244 files), secret/config/mapping audits, and frozen foundation replay.
After final stop-status review: 17 targeted dashboard tests passed.
Wheel builds offline and includes dashboard.html. Existing worker snapshots
succeeded without venue calls; initial snapshot showed active first canary and zero
orders. Headless desktop/mobile browser: no JS errors, no mobile overflow, button
enabled, invalid-token POST rejected (403), valid UI click intercepted (202).
No actual remote stop or live order was sent during these dashboard tests.

Review: implementor reviewed reader mutation boundaries, unknown/acknowledged
orders ahead of account state, corruption/missing journals, HTML injection, CSRF,
Host/Origin restrictions, failure reporting, and confirmation semantics. Local HTTP
security tests use an in-memory connection to respect the test network prohibition.

Limitations: Mac-only UI needs its process and AWS credentials; 30-second sampled
journal views are not streaming connection health. Display bounded with truncation
notice. No P&L, full machine metrics, alerts, remote sharing, or resume control.
Existing graceful controller cleanup handles stop; positions remain and unresolved
orders must still be reconciled. Next: canary lifecycle acceptance remains separate.

## MICRO-OPS-HOSTED-DASHBOARD-01 — Authenticated website preparation

Date: 2026-10-06. Status: local implementation/tests passed; publication pending
explicit approval of possible usage costs. User requested website access and asked
the implementor to choose a domain. Prepared hostname:
susqali.3.145.14.189.nip.io. Existing worker is PAID/ACTIVE in us-east-2, has public
IPv4 and empty ingress, and has no existing Caddy/nginx. Inventory changed nothing.

Completed worker-local journal reads, separate owner/viewer authority, exact fixed
sudo halt helper, restricted systemd units, Caddy HTTPS configuration, pinned release
checksum manifest, and deployment/rollback guide. Local Caddy 2.11.7 validation
passed. Complete HTTPS proxy test passed: anonymous 401, viewer token omitted,
forged-role viewer still read-only, bad Origin/token 403, owner fake halt 202. The
temporary CA test explicitly disables trust installation. No real halt invoked.
Eighteen targeted dashboard tests pass; shared full gate passed 2,312 tests at
95.08% coverage, Ruff/mypy (244 files), secret/config/mapping audits and frozen
replay. CI is tracked with the change.

Not yet complete: approved remote installation, systemd/sudoers verification,
public TLS issuance/login, sharing credentials privately, and operational checks.
No remote service installation or firewall mutation occurred during preparation.


## MICRO-OPS-HOSTED-DASHBOARD-02 — Approved publication verified

2026-10-06: User explicitly approved publication on the existing worker and possible
usage charges. PR #56 passed both CI gates and merged as 5413966. Immutable dashboard
source 447ef35 installed by 841f595e-4d3b-4218-acc4-012e46f08b75; trading stays on
95d2671. Caddyfile root:web-group 0640, configuration directory 0750; credential
environment root-only 0600. Sudoers/Caddy/systemd validation passed. Both dashboard
units active. Only TCP443 opened: sgr-01d2c9872dd5b9667. Let's Encrypt TLS-ALPN
certificate issued; HTTP80 and backend8765 are not exposed. Public HTTPS checks
passed with normal certificate verification: anonymous401, owner/viewer200, forged
viewer role cannot obtain control token, viewer stop403, bad Origin403, bad token403.
No valid real halt request sent. Independent private credentials saved only in ignored
data/private/dashboard-access.txt (0600). Website needs no running Mac monitor.
First canary remained active; repeated trading remained inactive. Public IP changes
require an address/configuration update. Trading lifecycle acceptance remains pending.


## MICRO-LAUNCH-01 — Signal policy and REST NO-fill correction

2026-10-06: Diagnosed current canary and scanned 92 mapped House contracts read-only.
No order or limit increase performed. Adjusted only production execution allowance
and age uncertainty scaling (D112), and corrected REST NO fill normalization
(D113). Targeted production, account-proof and durable-recovery tests pass; complete
gate in progress. Candidate CO-08 contracts 209/210 require fresh rule/book/account
validation in connected shadow before any one-share attempt. Repeated live remains
inactive until canary lifecycle and reconciliation pass.

Full local gate PASS: 2,316 tests (51.61s), 95%+ branch-aware coverage, strict
mypy on 244 source files, Ruff, secret/config/mapping audits and frozen replay.
All synthetic execution/recovery/failure tests passed; actual lifecycle remains
pending connected shadow and one-share canary.


## MICRO-LAUNCH-02 — Connected acceptance and unresolved first attempt

2026-10-06: PR #57 passed both CI gates and merged as 953f57a. Immutable
release dfd9c90 installed and verified. Connected CO-08 (209/210) shadow
completed 12 account checks and 12 exact decision replays: five eligible
intents, seven stale rejections, zero submissions, orders reconciled.
SSM acceptance a17976c1-26b1-446d-8060-7e32a33e5d33.

Authorized bounded live stage attempted one NO share on exchange 899 at
0.765, with original 60-second expiry. The journal claimed once and became
UNKNOWN without a venue identity. Session stopped after four account checks
and three evaluations with orders_reconciled=false. No replacement sent.
Complete subsequent order/fill histories and positions are empty, but this
does not supply the missing original receipt or resolve the durable UNKNOWN.
An identical-key, identical-payload recovery after expiry returned 400
VALIDATION_ERROR (expirationDate must be in the future), not the original
receipt. This is not evidence permitting release/reset of the original hold.
Continuous live service remains inactive; original read-only collector restored.

Review found error details were discarded: every post-claim exception becomes
UNKNOWN and HTTP error bodies are intentionally discarded. Add privacy-safe
allowlisted HTTP error codes, preflight refusal reasons and dispatch phase
diagnostics. Do not log credentials, bodies, exception messages from external
callbacks, or account payloads. All existing unknown-order holds, no-retry
semantics and reconciliation gates remain enforced. Targeted 47 tests pass.

Launch remains blocked by original identity/outcome recovery, not by dashboard
or continuous-service preparation. No canary fill, continuous trading, or
normal-size live readiness is claimed.

Diagnostic-fix full gate PASS: 2,323 tests (42.65s), 95.08% coverage,
Ruff, strict mypy (244 files), secret/config/mapping audits and frozen replay.


## MICRO-LAUNCH-03 — Proven unsent claims and account identity

2026-10-07: Fix pre-HTTP refusal classification with a dedicated durable event
and exact revision CAS. Tests verify blocked sends withdraw only the current
claim, UNKNOWN and concurrent revisions cannot withdraw, and failed durable
withdrawal preserves UNKNOWN. Existing timeout, HTTP and malformed receipt
checks remain fail closed. Full local gate PASS: 2,326 tests, 95.08% coverage,
Ruff, strict mypy, secret/config/mapping audits and frozen replay.

Connected diagnostic on original release reached an intercepted order send; no
order write was transmitted. Its final summary logging failed with a duplicate
event argument, so it is not a completed acceptance pass. Read-only complete
transaction history contains the opening deposit only; worker/server clocks
agree within one second. User confirmed API username matches their account;
website screenshots also show no current order, position or transaction.

Original uncertain claim and hold remain intact; continuous trading stays off.
Immutable release 7ed2f67 installed successfully (manifest, locked dependencies,
imports, configuration and replay): SSM a75ae589-2e40-4a8c-b51c-ccf39acf2d96.
Connected blocked-write verification PASS, SSM
3e552b80-6823-4b5e-8edb-552047a6abcb: forced preflight refusal after eight
evaluations produced one verified-unsent rejection with zero writes; natural
send path after three evaluations reached the interceptor and remained UNKNOWN.
One intercepted POST, zero actual order writes. Original UNKNOWN and its journal
event count unchanged in both checks. Read-only collector restored afterward.
Both CI runs passed for the functional revision. This is diagnostic verification,
not a live lifecycle pass or proof of the historical failure's cause.
Approved support email remains unsent due to browser denial.


## MICRO-LAUNCH-04 — Operator reset and confirmed receipt-parser defect

2026-10-07: D116 records the user's explicit instruction to cancel support contact
and move past the first request. Fresh complete account checks passed. Preserve
the original UNKNOWN journal in /var/lib/susqali/operator-ignored-20261007;
start a fresh operational journal without rewriting the original's state.
Initial transient service had expired; launch attempt did not start a process.
Recreated the same dashboard-controlled first-stage service and ran one canary
on verified release 7ed2f67, keeping continuous service inactive.

New one-share NO order on exchange 899 at 0.785 received a successful response
but failed receipt ingestion. Exact original-key/payload replay recovered its
stored 200 response: venue ID 18504332, quantityTraded=1, open=false. Actual
plain cash ALL metadata was non-null, which our parser incorrectly rejected.
Support that zero-relationship economics shape with exact amount checks and
regressions. This new order has a recovered identity and confirmed engine fill;
local lifecycle/account reconciliation and continuous launch remain pending.

Receipt-fix full local gate PASS: 2,341 tests (51.74s), 95.09% coverage,
Ruff, strict mypy, secret/config/mapping checks and frozen replay.

Release 221a45c installed; successful receipt ingestion restored venue identity.
Initial read-only lifecycle recovery stopped at invalid_order_fields. Fresh
official Order schema and the actual detail include quantityFilled and
terminalReasonCode, which our earlier parser omitted. Extend validation for the
current shape while retaining old durable witnesses. Targeted 135 tests PASS;
full gate running. No additional orders submitted during receipt/lifecycle work.

Combined receipt/order-schema full gate PASS: 2,349 tests (51.55s), 95.09%
coverage, Ruff, strict mypy, secret/config/mapping audits and frozen replay.
Read-only connected checks confirm positions, fills, economic transactions and
collateral parsers all accept the actual post-fill account responses.

The updated order parser passed the connected witness read. Recovery then
identified an exact 93-microsecond expiry difference: server millisecond
truncation of the original command. All other binding fields match. Apply only
exact millisecond-floor equivalence, preserve original command bytes, and emit
new candidate expiries at millisecond precision. No additional venue orders.

Combined final gate PASS: 2,352 tests (51.53s), 95.09% coverage, strict typing,
lint/format, secret/config/mapping audits and frozen replay. This includes exact
engine expiry precision handling and both near-mismatch rejection regressions.

Known-order lifecycle recovery now PASS: order 18504332 FILLED, quantity one.
Complete account reads are stable but economic proof rejected the trade's
settlementOption=YES display label. Permit known binary labels on trade entries
without changing signed fill, cash or cost-basis checks. Final combined gate
PASS: 2,357 tests (52.01s), 95.09% coverage and all static/config/replay audits.

Post-fill complete proof found display-only cent rounding: costBasis/summary
0.79 and cash 99999.22 versus exact FIFO/fill cost 0.785 and ledger cash
99999.215. Apply D118 display verification while retaining exact internal
account state and all lifecycle/linkage requirements. Targeted 66 tests PASS.
Final full gate PASS: 2,361 tests (51.89s), 95.08% coverage, strict typing,
lint/format, secret/config/mapping audits and frozen replay.


The installed 51ea833 release recovered order 18504332 as FILLED and passed
linked purchase startup proof with exact cash 99999.215, one share and no
unresolved operational orders (SSM 045bb7ff-e3eb-4022-8e11-1dad85335ff7).
Under existing continuous-stage authority, migrate this reconciled journal to
/var/lib/susqali/trading, update dashboard reader and enable continuous one-share
canary on markets 209/210 (c99a7638-07c7-42b6-a5c3-89cb497161fe).

A final freshness gate rejected one intent before HTTP. A second actual order,
18593020, was placed at YES 0.805 and cancelled with zero fills. Its missing
cancellation acknowledgement caused recovery to remain UNKNOWN because our DTO
discarded the engine's explicit UserRequested terminal reason. Stop continuous
service during diagnosis; retain all holds/journal. Apply D119 with positive,
unknown-reason, missing-quantity and conflicting-fill replay regressions.


## MICRO-LAUNCH-05 — Resume interrupted continuous canary (2026-10-16)

Renewed AWS access using the Ali browser profile. Worker state check
397f7cc4-d2c2-4b81-8f08-c045a54917ff confirms trading inactive, dashboard/web
active, no HALT markers, retained one-share filled position and zero open orders.
Release 4f3a2d3 remains installed; both CI runs passed and PR60 remains open.
Fresh startup eca815d7-0a3b-4afa-a55c-3f739ba74eb0 failed closed. Sanitized
diagnostic 547e255d-450e-42e5-a837-fe0cb34a31d2 identifies collateral_fields_invalid.
Current scoped collateral response is data=[] plus availableAdvance=0; refreshed
official docs confirm the new envelope. Apply D120, preserving cash-only spending.
Trading remains stopped pending fresh account proof and corrected deployment.


Full local gate PASS: 2,373 tests (51.69s), 95.09% coverage, strict typing,
lint/format, secret/config/mapping audit and frozen replay. Both CI checks passed
on e78036d; runtime source/config identical to installed 6bedf32. Staging command
4f215290-8200-4187-8ea0-00c218a3a82e verified manifest, pinned wheel and replay.
Fresh linked account startup 9190b29e-f4e0-458a-a362-3ec9bc222930 PASS: exact cash
99999.215, one held share, all three retained intents terminal.
Resume 43b94494-1137-46bb-bc77-37a933f27337 switched the trading and dashboard
reader to 6bedf32. Initial progress 6376cee6-c52a-4dd1-b5ca-6cf59b563f86 shows
active trading, fresh linked account snapshot, zero restarts and dashboard errors.
Clock synchronized; dashboard anonymous HTTPS returns 401; root-owned helper
sets both persistent HALT markers and stops both controllers. No new resources
or risk-limit increase. Initial live cycles still under observation; no claim of
extended soak, normal-size live acceptance or a new fill in this resumed run.


Subsequent live observation a794dea9-42bc-4b43-bbd9-d80ae692342a failed startup
with no new decisions or orders. Stop restart loop; do not infer health from an
active process. Corrected bounded shadow diagnostic
1677a002-5c91-4548-9721-9be2ed8a7fc0 identifies invalid_realtime_session.
The authenticated mint response retains its five fields but now points to the
venue's realtime.thesuper.market host; official documentation confirms custom
realtime hosts. Apply D121 exact-host allowlist update. Focused 26 tests pass;
full gate running. Trading remains paused while the connection fix is verified.


Final connection-fix gate PASS: 2,380 tests (51.83s), 95.09% coverage and all
static/config/mapping/secret/replay checks. Both CI runs PASS on 014a42c.
Immutable staging cac563d9-aa63-46a8-87fe-86b476cfb6b7 verified pinned installation
and replay. Connected shadow 6fc7e5ff-ed9f-41b1-86ff-54ae9cf6364a PASS: three
account checks, two evaluations, no attempts, reconciled orders.

Resume 55768b3a-d67b-4b0e-a277-1b6ccb110e06 enabled final release 014a42c.
Live progress 72659fcf-9ba9-4529-8efd-505ae61828e7 confirms automatic one-share
NO fill 43611068 at 0.795, subsequent fresh linked purchase proof with exact cash
99998.420 and two held shares, then next automatic order 43612449. This verifies
the actual repeated loop, not only a process start. Zero process restarts; fresh
dashboard render and no reader errors. Pending new orders retain their holds
until normal scoped recovery. Existing risk caps and source age gates unchanged.

## MACRO-LAUNCH-CANARY-01 — Continuous one-share contest execution operational

PASS WITH LIMITATIONS: actual placement/fill/cancellation recovery, exact linked
BUY-account accounting, fresh reference/execution decision gates, durable repeated
execution, supervised deployment and authenticated dashboard are connected.
Owner dashboard review requested; independent work continues under the existing
explicit continuous canary authority. This does not authorize larger sizing,
external-venue execution, all-market scope, sales/netting/settlements or claim an
extended operational soak. Historical unidentified request remains archived
unchanged under D116, not reclassified. No support contact sent.

Owner personal review received: "Dashboard looks correct." Record the canary
review complete; this confirms the dashboard inspection and does not increase
the existing canary limits or waive the remaining operating limitations.


## MICRO-OPS-OWNER-PAUSE — Persistent stop verified (2026-10-16)

D122 supersedes prior continuous launch authority. SSM
c937da79-3786-44f9-8cb7-06b9a464d930 executed the existing dashboard halt helper.
Verified trading inactive; both /var/lib/susqali/trading/HALT and
/var/lib/susqali/live-ececbfe/HALT exist, mode 600 and owned by susqali.
Dashboard and HTTPS web services remain active. Retained account journal matches
its last snapshot: seven held shares, zero open orders. No sale/liquidation was
performed. Both markers block service restart. Full buy/sell functionality is
not implemented; it is the required next functional work before any resumption.

## 2026-10-16 — MICRO-EXEC-BUY-SELL-01: backed exits and exact sale proof

Implemented explicit SELL decisions and transport, owned-share holds, strict
canonical receipt binding, SELL limit-price recovery, FIFO cash/cost basis and
realized P&L proof, preserved opening/peak equity across loss/restart, schema-2
action records with original BUY replay compatibility, and dashboard actions.
Policy supports sales under unchanged hard caps; no live authority granted.

Full scripts/check.py PASS: 2433 tests, 95.06% branch-inclusive coverage,
247 strict type-checked files, Ruff, secret scan, config/mapping checks and saved
replay baselines. In-process controller BUY–SELL–BUY passes across restart; YES/NO
partial/full sale, FIFO gain/loss, oversell, converted receipts and limit violations
are covered. Review confirmed older settlement research replay must reject sales
rather than accidentally simulating another purchase.

AWS pause recheck 43a4d208-196d-4259-bd5f-679ca9849a1b SUCCESS: both HALTs present,
trading inactive, seven NO shares, zero open orders, dashboard online. No order
endpoints called in this work. Candidate wheel, CI and connected isolated-copy
read-only proof pending. Actual venue SELL acceptance remains unverified; owner
review and explicit stage approval are required before a bounded live sale.
