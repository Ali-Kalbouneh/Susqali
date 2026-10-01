# MACRO-FINANCE-01 review guide

Status: local deterministic research pipeline; personal review pending before
this macro checkpoint can be treated as accepted. No venue order endpoint or
account credential is used.

## Review order

1. `src/susqali/finance/decision.py`: synchronized quote selection and
   freshness; reference-source completeness; uncertainty and edge formulas;
   YES/NO side choice; maker/taker selection; order and portfolio risk gates;
   timing prerequisites; proposal construction.
2. `src/susqali/valuation/edge.py` and `src/susqali/risk/{engine,portfolio}.py`:
   per-share edge/cost treatment and exact joint-outcome payoffs.
3. `src/susqali/strategy/timing.py`: persistence, debounce, and the explicit
   prohibition on submission authority.
4. `tests/integration/test_financial_pipeline.py` plus
   `tests/baselines/finance-v2.json`, then `tests/unit/test_financial_decision.py`.
5. Decisions D026–D028 and this guide's limitations below.

## Hand-checked example

Synthetic normalized books have Kalshi and Polymarket midpoint 0.70 with full
spread 0.02; Susquehanna YES bid/ask 0.40/0.50; size 100 each side. Mapping
penalty is 0.01. The uncertainty model is

`max(floor 0.01, weighted spread 0.02, disagreement 0, normalized age 0, mapping 0.01) = 0.02`.

With uncertainty aversion 0, per-contract cost 0.01, and the YES ask at 0.50:

`YES net edge per share = 0.70 - 0.50 - 0.01 - 0 × 0.02 = 0.19`.

At 10 shares the purchase cost is 5 SUSQies. The 0.01 per-share execution
allowance reserves another 0.10, so the order risk loss is 5.10 SUSQies. The
complete one-market outcome set is `{NO, YES}`; portfolio scenario losses are
`{5.10, 0}`, so total worst-case loss is 5.10. The saved baseline asserts a proposed
YES taker intent with order and portfolio risk approval. It is a synthetic
formula fixture, not an observation or evidence that the edge is profitable.

## Questions for review

- Is the per-share fee/cost placement and uncertainty charge consistent with
  the intended settlement economics?
- Are both binary-side executable prices and passive maker prices represented
  correctly for the venue's actual complementary-contract mechanics?
- Are free balance, existing contract exposure, total equity, group membership,
  and joint outcomes required to originate from one coherent account snapshot?
- Should any mapping, reference freshness, disagreement, size, or risk threshold
  fail more conservatively before this can be connected to a strategy?
- Is the treatment of caller-declared mapping approval and outcome completeness
  acceptable for research replay (they are not authoritative controls)?

## Explicit limits and blocked scope

This pipeline receives canonical quote state and an `OrderRiskRequest`-style
quantity from its caller, rejecting sizes above fractional Kelly and hard caps. It does not parse venue data, refresh mapping rules,
authenticate approval, derive account state, persist reservations, cancel orders,
measure live fill probability, calibrate maker queue position, or submit an
order. Maker fill assumptions and group assignments are not empirical. Scenario
completeness is an explicit caller assertion. No random Monte Carlo result is
claimed; loss tests enumerate exact supplied joint outcomes. The adapter API
contract fixtures were not changed, and remote CI was not run. These limitations
keep the result a reproducible offline proposal, not live-data or trading
readiness.

## Semantic review and verification

Local status: PASS WITH LIMITATIONS, pending personal review.

| Spec requirement | Verified behavior | Regression coverage |
|---|---|---|
| 4.1, 4.3, 12.2 | Deterministic Decimal results and versioned replay | Hostile Decimal contexts; reordered sources; separate processes; finance-v2 baseline |
| 4.4, 20 | Stale, future, unreconciled, inconsistent, or ambiguous inputs reject | Account state and duplicate venue identity tests |
| 8.4, 10.8 | Every proposed trade has a research candidate with source evidence | Candidate/intent association and identity tests |
| 10.5, 10.9–10.12 | Costs consume balance and scenario budgets; fractional Kelly caps total contract stake; disagreement rejects | Hand-calculated fee and 19-versus-20-share Kelly boundaries |
| 10.13 | Opposite-side signals cannot share persistence or evade debounce | Signal flip and timestamp regressions |
| 13.1, MICRO-SIM-01 | Partial/complete/missed fills have exact quantity and purchase-cost accounting | Integer-oracle property test, fractional crossing, market/time binding, inconsistent result rejection |

`.venv/bin/python scripts/check.py`: 584 tests pass, 97.51% aggregate branch-aware
coverage, strict typing on 67 files, formatting/lint, secret scan, mapping/config
diagnostics, and unchanged foundation replay. Finance and fill modules have 97%
and 96% measured branch-aware coverage. Build and fresh installed-wheel replay/
live-mode rejection pass. Strict hash-verified dependency audit found no known
vulnerabilities. Remote CI is reported separately after push.

The pipeline is a research composition, not full live compliance with section
10.11: durable reservations, authoritative mapping/account reconciliation, daily/
strategy loss accounting, API-error controls, and operational kill-switch wiring
are still prerequisites for execution. The fill simulator models one event at a
time and purchase cost before fees, not a persistent ledger or shared-depth
matching engine. Repeating an input repeats a hypothetical result; an eventual
accounting writer must apply each fill idempotently. Gamma and model thresholds
remain uncalibrated. No performance/soak claim is made.

Please review the all-in cost/Kelly assumptions and the caller-asserted account,
mapping, and outcome proofs before accepting MACRO-FINANCE-01. Safe independent
work can continue on execution-state tests; live orders remain blocked.

Personal review accepted by the user on 2026-10-01 with the stated limitations.
No canary/live-order authorization is inferred.
