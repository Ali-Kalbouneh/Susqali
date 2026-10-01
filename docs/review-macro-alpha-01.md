# MACRO-ALPHA-01 review guide

## Status

**PASS WITH LIMITATIONS — personal review pending.** The research-only detector
and hypothesis-recording capability is implemented and passes the local full
gate. This is not evidence of profitability or readiness to promote any detector.

## Completed capability

- Six pure detectors return one common, typed `OpportunityCandidate` contract.
- Structural candidates require explicit payoff-equivalence inputs and include
  fees, outcome scenarios, capacity, evidence IDs, invalidation, and execution
  assumptions.
- Multi-leg candidates include negative partial-fill scenarios unless the caller
  declares atomic execution or a reviewed legging bound.
- Hypotheses are versioned, scored for research prioritization, carry warnings
  for leakage, multiple testing, and insufficient samples, and retain rejection
  or retirement reasons.
- Authority transitions are constrained in the research registry. Promotion
  evidence is declarative caller input, not an authentication or approval service.

## Key files and suggested review order

1. `src/susqali/research/opportunities.py` — payoff transformations, executable
   prices, costs, capacity, and partial-fill scenarios.
2. `src/susqali/research/hypotheses.py` — score, warning penalties, registry
   transitions, and the boundary between declared evidence and real authorization.
3. `tests/unit/test_opportunities.py` and `tests/unit/test_hypotheses.py` — false
   positives, invalid inputs, partial fills, transition gates.
4. `tests/integration/test_opportunity_research.py` — deterministic synthetic
   detector-to-registry path.
5. `docs/decision_log.md` entries D017–D019 — stated assumptions.

## Automated tests run

`.venv/bin/python scripts/check.py`: PASS; 541 tests, 97.80% branch-aware
aggregate coverage (95% required), opportunity and hypothesis modules each at
100% measured statement/branch coverage, Ruff and strict mypy on 60 files pass,
secret scan and config/mapping diagnostics pass.

The existing `foundation-v1` replay baseline is unchanged and reproduced with
the same digest. The synthetic Alpha integration input is evaluated twice and
produces identical candidate and registry records. Detector-specific replay,
out-of-sample comparison, restart recovery, and empirical fill attribution are
not implemented.

## Known limitations and blocked actions

- There is no tournament-observed dataset, sustained live-data shadow run,
  out-of-sample result, calibrated fill probability, or opportunity attribution.
- The macro spec's evidence requirements for detector promotion therefore remain
  unmet; every hypothesis and detector stays research-only.
- Mapping and logical-payoff booleans are caller declarations, not proofs. Fresh
   contract rules are not currently fetched or checksum-validated.
- Pure order/portfolio checks and non-submitting timing proposals now exist, but
  are not integrated with the detectors. Sizing, execution, durable reservations,
  persistence, and account reconciliation remain absent. No order can be submitted.
- Local latency/resource/soak tests and GitHub CI have not run; no venue contract
  changes were made in this checkpoint.

## Questions for personal review

1. Are the YES/NO and subset/superset payoff transformations correct for the
   intended Susquehanna settlement rules once those rules are freshly verified?
2. Is the `0.25` flat research-score warning penalty a useful ranking heuristic,
   or should it be configurable/versioned before any historic comparison?
3. Should any detector remain on the roadmap if the required OOS/fill evidence
   cannot be collected before the competition window?

## Work that continues / remains blocked

While review is pending, continue with the independent portfolio-risk checkpoint
(`MICRO-RISK-02`); the per-order/per-contract/balance foundation (`MICRO-RISK-01`)
is complete. Canary/live status changes, live orders,
venue credential use, mapping approval, and any claim of profitable behavior
remain blocked.

## Review corrections

See MICRO-REVIEW-01 in the checkpoint log. Regression coverage now includes
registry updates after transitions, immutable collections, Decimal-context
isolation, version-2 candidate identity, and multi-leg partial-fill downside.
The installed artifact matches the foundation replay baseline and rejects live
mode; strict dependency auditing reports no known vulnerabilities.

Personal review accepted by the user on 2026-10-01 with the stated limitations.
No canary/live-order authorization is inferred.
