# First prompt for Codex

Copy and send the text below after opening this repository as the Codex project.

---

Read `AGENTS.md` and then read `docs/PROJECT_SPEC.md` completely before making changes. Also inspect `docs/MARKET_MAPPING_REPORT.md`, `config/market_mappings.json`, and `research/market_mappings.csv`.

Begin Phase 0 with `MICRO-FOUNDATION-01`. First inspect the repository, identify any existing files or user changes that must be preserved, and present a concise implementation plan. Then build the reproducible Python project foundation described in the specification: modular package structure, pinned dependencies and lockfile, typed configuration, secret boundaries, test runner, formatter/linter, type checker, CI checks, and the required status, checkpoint, and decision logs.

Validate the supplied JSON and CSV mapping artifacts, but do not assume their market definitions are permanently equivalent. Do not implement a monolithic bot. Do not place orders, call live order-creation endpoints, create paid AWS resources, or expose services. Do not ask me to paste credentials into chat or commit them to the repository. Keep live trading disabled by construction.

Run the relevant checks and tests, record the exact results, and report completion using the MICRO checkpoint protocol. After `MICRO-FOUNDATION-01` passes, continue with the next safe foundation work specified in the project brief unless you encounter a decision that would materially change scope or cross a safety boundary.

---
