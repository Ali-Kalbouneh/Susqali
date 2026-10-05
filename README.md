# Predictions Cup Trading Bot

This repository is the implementation workspace for an automated Susquehanna Predictions Cup trading system. The system will use Kalshi and Polymarket as primary reference venues while also researching arbitrage, relative value, market making, stale quotes, complete-set inconsistencies, execution improvements, and other testable sources of positive expected value.

## Start here

1. Read `AGENTS.md`.
2. Read `docs/PROJECT_SPEC.md` in full. It is the authoritative project brief.
3. Review `docs/MARKET_MAPPING_REPORT.md` and the machine-readable registry in `config/market_mappings.json`.
4. Open this repository as the Codex project and use the prompt in `CODEX_START_PROMPT.md`.
5. Keep all real credentials outside Git. Phase 0 needs no credentials and does not read `.env`. Follow the later adapter-specific setup instructions when authenticated access is needed; never upload or commit `.env` or private-key files.

## Included handoff files

- `AGENTS.md` — project-level operating instructions for Codex.
- `CODEX_START_PROMPT.md` — the first prompt to give Codex.
- `docs/PROJECT_SPEC.md` — architecture, financial logic, risk controls, implementation standards, checkpoints, testing policy, and AWS plan.
- `docs/MARKET_MAPPING_REPORT.md` — human-readable mapping research and known exceptions.
- `config/market_mappings.json` — authoritative machine-readable starting registry.
- `research/market_mappings.csv` — flat research/audit export of the registry.
- `.env.example` — names of configuration variables; contains no credentials.
- `.gitignore` — protection against committing credentials, local state, generated data, and infrastructure state.

## Safety boundary at handoff

The foundation now includes offline valuation/risk decisions, recorded taker
simulation with durable account evidence, and versioned research attribution and
challenger replay. It contains no credentials, real order transport, deployed cloud
infrastructure, or authorization to trade. Live trading remains disabled until
the required tests, checkpoint reviews, and explicit user approval are complete.

## Mapping warning

The supplied mappings are a research snapshot, not permanent proof of contract equivalence. Before any mapping can influence an order, the implementation must refresh venue metadata and rules, verify identifiers, compute rule checksums, apply the mapping eligibility policy, and disable mappings whose definitions have changed.

## Development quickstart

Install uv **0.12.20**, then run from this repository:

```sh
uv python install 3.13.15
uv sync --locked
uv run --locked python scripts/check.py
uv run --locked susqali check-config
uv run --locked susqali check-research-config
uv run --locked susqali audit-mappings
uv run --locked susqali replay tests/fixtures/replay/foundation-v1.jsonl
uv build --no-build-isolation
uv run --locked python scripts/wheel_smoke.py
```

No API keys are needed for the offline checks. Initial sync and the fresh-wheel
check download hash-verified dependencies; the test suite runs offline. Use `uv run --locked` to avoid
silently changing the lockfile. `BOT_MODE=live` and `BOT_MODE=canary` are rejected.
Configuration lives in `config/defaults.toml` and `config/risk.toml`. No `.env`
file is read. The CLI provides explicitly invoked bounded read-only probes; it has no daemon
or order-submission command.

In this workspace uv was installed locally at `.bootstrap-venv/bin/uv`. You can
run the already-installed offline checks with `.venv/bin/python scripts/check.py`.
To use local uv without a global cache, run
`.bootstrap-venv/bin/uv run --locked --offline --cache-dir .uv-cache susqali check-config`.

The foundation replay fixture is synthetic and produces two observations, three rejections,
one duplicate, and zero orders. The saved baseline verifies exact repeatability.
It does not evaluate profitability or simulate fills.

## Offline research inputs and artifacts

`config/research.toml` supplies explicit synthetic starting cash, execution costs,
queue assumptions and timed-markout windows. These do not alter the application's
zero exposure limits, establish venue fees, or authorize live orders. Unknown
fields, non-decimal financial inputs and invalid measurement windows are rejected.
The typed `susqali.app.research.run_recorded_research` bridge accepts an already
validated frozen `ResearchModel`; a general CLI model loader is not implemented.

Verify a previously published research summary without printing its contents:

```sh
uv run --locked susqali inspect-research DIGEST --directory artifacts/research
```

`DIGEST` is the SHA-256 identifier returned by `ResearchArtifactStore.append`.
Inspection is read-only; it verifies checksum and research-only envelope, not
provenance, profitability, full payload semantics or model-promotion eligibility.
It deliberately does not echo arbitrary fields from an artifact. Runtime research
artifacts and account databases must remain outside version control. The sparse
synthetic baseline is a reproducibility test, not independent profitability proof.

The dependency advisory check is separate from the offline gate:

```sh
mkdir -p artifacts
uv export --locked --no-emit-project --format requirements-txt --output-file artifacts/audit-requirements.txt
uv run --locked pip-audit --strict --require-hashes --disable-pip -r artifacts/audit-requirements.txt
```

The advisory check, dependency/runtime installation and fresh-wheel dependency
installation require network access. Offline checks contact no venue account.

Architecture and boundaries: [docs/architecture.md](docs/architecture.md).
Progress: [implementation status](docs/implementation_status.json),
[checkpoint log](docs/checkpoint_log.md), and [decision log](docs/decision_log.md).

## Read-only live integration

`uv run --locked susqali probe-public --polymarket-market-id 1280801 --kalshi-ticker KXHOUSERACE-AL02-26-D`
performs bounded public GET diagnostics. It never enables a mapping or order
submission; a parsed or HTTP-success response alone does not prove readiness.

The authenticated tournament transport reads an explicitly selected existing AWS
Secrets Manager JSON field through the AWS CLI, keeping the value in memory.
Keep actual keys in Secrets Manager, not `.env`; local configuration needs only
secret identifiers, profile and Region. No `.env` loader was added. The shadow
application bridge hard-disables mapping authority and uses hypothetical balances.
Sustained three-venue shadow readiness is still pending; see
`docs/implementation_status.json` and the MICRO-DATA-05/MICRO-SHADOW-01 log.


### Authenticated WebSocket pilot

```sh
uv run --locked susqali probe-streams --duration 35
```

This explicitly invoked command retrieves the existing `proj/Susqali` secret
using profile `Susqali` in `us-east-2`. Its JSON fields are
`Kalshi_API_KEY_ID`, `Kalshi_API_PRIVATE_KEY`, and `Susquehanna_API_KEY_ID`.
Values stay in memory and are never printed or written to `.env`.

The duration is bounded to 1–300 seconds. The AL-02 Democratic Kalshi orderbook, Susquehanna private tournament market
channel and Polymarket public YES-token market channel are subscribed.
Susquehanna REST snapshots bootstrap and periodically refresh engine state;
token minting is the only permitted POST. No personal order/fill channel is
subscribed. Both sockets close at completion. The output contains health
counters only, with mapping approval, order submission and shadow readiness false.

A 35-second live pilot authenticated and subscribed both venues with no failures.
Kalshi supplied one snapshot without a source timestamp, so it stayed degraded.
Susquehanna supplied seven healthy REST snapshots. Neither feed pushed a market
update during that quiet interval. Polymarket public streaming is now implemented as a conservative snapshot pilot;
sustained multi-market capture, account reconciliation and whole-system shadow
testing remain unfinished.


Run the public Polymarket pilot independently, without AWS credentials:

```sh
uv run --locked susqali probe-polymarket-stream --duration 25
```

It checks fresh Gamma market ID/title, explicit YES/NO labels and open book state
before subscribing to the verified YES token. The HTTP client identifies itself
as Susqali; it does not impersonate a browser. The driver sends PING every ten
seconds and requires PONG. Relevant incremental price changes trigger a new
full snapshot; known sibling-only changes/trades cannot refresh the YES book.
Unknown conditions/tokens, malformed frames and regressing/conflicting book
versions fail closed. Recovery is bounded to 30 connections, one-second minimum
resnapshot spacing and three connection faults. This pilot is not an incremental
depth service or unattended worker, and optional feature broadcasts are disabled.

### Durable bounded capture and recovery

```sh
uv run --locked susqali capture-live --duration 300 --directory data/runtime/capture
uv run --locked susqali capture-live --duration 180 --market-id 318 --market-id 319 --directory data/runtime/two-markets
uv run --locked susqali verify-journal data/runtime/capture/capture-SEGMENT.sqlite3
uv run --locked susqali replay-capture data/runtime/capture/capture-SEGMENT.sqlite3
uv run --locked susqali probe-account
uv run --locked susqali probe-rules --market-id 318
```

Inspect the returned segment paths for the actual journal filenames. Capture
supports up to four selected eligible contracts, using isolated identities and
60-second segments. It records canonical quotes, source/receipt clocks, gaps and
real-clock evaluations in checksummed SQLite journals; original wire messages
are not recorded. Each completed segment has an exact replay export, verified
backup and identical blocked shadow replay. Journals survive a process crash;
restart obtains fresh snapshots rather than trusting saved synchronization state.

The research policy supplies hypothetical cash and costs. All mapping authority
and live orders remain disabled. Account diagnostics expose counts/checks only;
they do not assert real account reconciliation. A shared process-local limiter
reserves headroom below the tournament's read budget. Run one worker per key.
Runtime files are private and ignored by Git; keep secrets in Secrets Manager.

`archive-journal <journal> <new.zip>` creates a bounded, verified local archive;
`restore-journal <archive.zip> <new-directory>` checks its manifest, chain and
replay export without overwriting existing state. `check-health <directory>`
checks disk reserve and completed-segment heartbeat, not market readiness.
See [the review guide](docs/reviews/MACRO-DATA-02.md) for tested evidence and
remaining gaps, and [the AWS runbook](infra/README.md) for review-only definitions.


The connected first-order runner is available as:

```sh
SUSQALI_RELEASE_REVISION=<40-character-source-revision> susqali run-bot --instance-role --duration 300 --directory /private/runtime/bot
```

The command defaults to shadow. `--execute` enables the authorized bounded first
order: one share, one attempt, existing spending caps, fresh mapping/account/feed
checks, durable decisions and order recovery. `--market-id` selects validated
reference mappings; the initial default is AL-02 Democratic and Republican.
Create `HALT` in the runtime directory to stop new exposure. An executing session
reconciles and cancels known open orders on exit. An unresolved order preserves
its reservation and prevents another attempt. This first-order controller does
not repeatedly trade an already traded portfolio.
