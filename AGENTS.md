# Project instructions for Codex

## Authority and required reading

Before implementing or changing this project:

1. Read `docs/PROJECT_SPEC.md` completely. Treat it as the authoritative implementation, financial, risk, testing, and operating specification.
2. Read `docs/MARKET_MAPPING_REPORT.md` and inspect `config/market_mappings.json` before implementing market matching or valuation.
3. If a later explicit user instruction conflicts with the project specification, follow the later instruction and record the change in the decision log.

## Initial assignment

Begin with Phase 0 and `MICRO-FOUNDATION-01`. Build a modular, reproducible Python foundation with tests, static checks, typed configuration, secret boundaries, and the checkpoint/status records required by the specification. Do not skip ahead to a monolithic trading script.

## Permanent safety rules

- Default to research, replay, simulation, or read-only operation.
- Never place a live order or call an order-creation endpoint without explicit user approval for that stage.
- Never create paid cloud resources, deploy infrastructure, or expose a network service without explicit user approval.
- Never ask the user to paste credentials into chat, source files, fixtures, logs, or documentation.
- Never commit `.env`, wallet material, private keys, API secrets, credential caches, runtime databases, raw account data, or Terraform state.
- Redact authentication headers and credentials from all output.
- Treat Kalshi and Polymarket as reference venues unless the user explicitly expands execution scope.
- Do not add authenticated Polymarket trading merely to improve market-data quality; use its public CLOB market feed for reference data unless private account or execution functionality is explicitly requested.
- Fail closed when market data, mappings, account state, or reconciliation is stale, inconsistent, or incomplete.

## Engineering and review rules

- Preserve deterministic decision logic and replayability.
- Keep venue adapters separate from strategy, risk, and execution logic.
- Use integers or decimal arithmetic for prices, quantities, and balances; do not use binary floating point for financial state.
- Add tests with each meaningful behavior change.
- Apply the MICRO and MACRO checkpoint protocols in `docs/PROJECT_SPEC.md`.
- At a MACRO checkpoint, request the user's personal review but continue safe independent work if the user does not answer. Pending review is not approval to cross a safety-critical gate.
- Keep the machine-readable implementation status, human-readable checkpoint log, and decision log current.
- Verify current official API documentation and tournament rules before depending on endpoints, authentication, limits, schemas, or order semantics.
- Treat `config/market_mappings.json` as a versioned starting artifact. Require fresh metadata and rule validation before enabling a mapping.

## AWS boundary

When the AWS phase begins, follow section 18 of `docs/PROJECT_SPEC.md`, including the official Agent Toolkit setup instructions. AWS authentication requires the user's direct participation. Installation or login does not authorize resource creation or deployment.
