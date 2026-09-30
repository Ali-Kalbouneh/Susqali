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

`.venv/bin/python scripts/check.py`: PASS; 469 tests, 97.14% branch-aware
aggregate coverage (95% required), opportunity and hypothesis modules each at
100% measured statement/branch coverage, Ruff and strict mypy on 51 files pass,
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
- Risk sizing, portfolio limits, order intents, execution, persistence, and
  account reconciliation are absent. No order can be submitted by this code.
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

While review is pending, continue with the independent half-complete pure risk
engine checkpoint (`MICRO-RISK-01`). Canary/live status changes, live orders,
venue credential use, mapping approval, and any claim of profitable behavior
remain blocked.
