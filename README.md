# Predictions Cup Trading Bot

This repository is the implementation workspace for an automated Susquehanna Predictions Cup trading system. The system will use Kalshi and Polymarket as primary reference venues while also researching arbitrage, relative value, market making, stale quotes, complete-set inconsistencies, execution improvements, and other testable sources of positive expected value.

## Start here

1. Read `AGENTS.md`.
2. Read `docs/PROJECT_SPEC.md` in full. It is the authoritative project brief.
3. Review `docs/MARKET_MAPPING_REPORT.md` and the machine-readable registry in `config/market_mappings.json`.
4. Open this repository as the Codex project and use the prompt in `CODEX_START_PROMPT.md`.
5. Keep all real credentials outside Git. When the configuration loader exists, copy `.env.example` to `.env` locally and fill in the real values yourself. Never upload or commit `.env` or private-key files.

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

This bundle contains specifications and research only. It contains no API credentials, trading code, cloud infrastructure, or authorization to place orders. The first implementation phase is the reproducible repository foundation. Live trading remains disabled until the required tests, checkpoint reviews, and explicit user approval are complete.

## Mapping warning

The supplied mappings are a research snapshot, not permanent proof of contract equivalence. Before any mapping can influence an order, the implementation must refresh venue metadata and rules, verify identifiers, compute rule checksums, apply the mapping eligibility policy, and disable mappings whose definitions have changed.
