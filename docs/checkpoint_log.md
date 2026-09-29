# Checkpoint log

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
delta. Gap detection is covered; live transport, reconnection, and requesting a
fresh snapshot after a gap are not implemented and must be done before claiming
the adapter checkpoint complete. Sources/auth caveats: `docs/api-readiness.md`.

No credential or network client is present. The incremental tests pass;
checkpoint status remains in progress until recovery semantics and the full
Phase 1 adapter scope are complete and reviewed.

Current offline gate: `.venv/bin/python scripts/check.py` passes with 219 tests,
98.11% aggregate statement/branch coverage, Ruff and strict mypy (30 Python
files); secret scan and existing config/mapping/replay diagnostics pass. The
Kalshi discovery parser is 94% and orderbook parser 95% branch-measured coverage.
No live venue calls, key access, or external state changes occurred.
