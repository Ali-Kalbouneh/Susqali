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

Phase 0 adds an offline Python foundation. It contains no API credentials, order submission, cloud infrastructure, or authorization to place orders. Live trading remains disabled until the required tests, checkpoint reviews, and explicit user approval are complete.

## Mapping warning

The supplied mappings are a research snapshot, not permanent proof of contract equivalence. Before any mapping can influence an order, the implementation must refresh venue metadata and rules, verify identifiers, compute rule checksums, apply the mapping eligibility policy, and disable mappings whose definitions have changed.

## Development quickstart

Install uv **0.12.20**, then run from this repository:

```sh
uv python install 3.13.15
uv sync --locked
uv run --locked python scripts/check.py
uv run --locked susqali check-config
uv run --locked susqali audit-mappings
uv run --locked susqali replay tests/fixtures/replay/foundation-v1.jsonl
uv build --no-build-isolation
uv run --locked python scripts/wheel_smoke.py
```

No API keys are needed. The first sync downloads development dependencies; the
application and tests themselves run offline. Use `uv run --locked` to avoid
silently changing the lockfile. `BOT_MODE=live` and `BOT_MODE=canary` are rejected.
Configuration lives in `config/defaults.toml` and `config/risk.toml`. No `.env`
file is read. The current CLI has no daemon, venue connection, or order command.

In this workspace uv was installed locally at `.bootstrap-venv/bin/uv`. You can
run the already-installed offline checks with `.venv/bin/python scripts/check.py`.
To use local uv without a global cache, run
`.bootstrap-venv/bin/uv run --locked --offline --cache-dir .uv-cache susqali check-config`.

The replay fixture is synthetic and produces two observations, three rejections,
one duplicate, and zero orders. The saved baseline verifies exact repeatability.
It does not evaluate profitability or simulate fills.

The dependency advisory check is separate from the offline gate:

```sh
mkdir -p artifacts
uv export --locked --no-emit-project --format requirements-txt --output-file artifacts/audit-requirements.txt
uv run --locked pip-audit --strict --require-hashes --disable-pip -r artifacts/audit-requirements.txt
```

Only the advisory check and initial dependency/runtime installation require
network access. No venue account is contacted.

Architecture and boundaries: [docs/architecture.md](docs/architecture.md).
Progress: [implementation status](docs/implementation_status.json),
[checkpoint log](docs/checkpoint_log.md), and [decision log](docs/decision_log.md).
