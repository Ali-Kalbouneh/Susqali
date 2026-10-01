# MACRO CHECKPOINT MACRO-DATA-02: durable live capture/replay boundary

Status: **PASS WITH LIMITATIONS; REVIEWED AND ACCEPTED WITH LIMITATIONS**. This establishes durable
canonical capture and blocked replay, not MACRO-SHADOW-01 readiness.

Completed capability: up to four isolated contract identities, three venue
feeds, transactional hash-chained journals, periodic real-clock evaluation,
verified backup/export, deterministic blocked shadow replay, local compressed
archive/restore, disk reserve and private completed-segment heartbeat. Scoped
account and fresh-rule diagnostics remain separate evidence with no authority.

Key files and suggested personal review order:

1. `src/susqali/storage/live.py` and `storage/archive.py`: durability, chain,
   corruption handling, archive bounds and refusal to overwrite.
2. `src/susqali/app/capture.py` and `captured_shadow.py`: storage failures cancel
   all streams, real clocks are preserved, hypothetical account and mapping gate.
3. `src/susqali/adapters/susq/budget.py`, `account.py` and `app/account_probe.py`:
   read headroom, exact financial fields, pagination and absent atomic proof.
4. `src/susqali/operations/capture_markets.py`, `app/rule_probe.py` and
   `infra/shadow.json`: identity versus rule approval, Region and IAM boundaries.
5. `tests/integration/test_journal_recovery.py` and `test_capture_app.py`:
   process crash, disk/storage faults, multiple markets and delayed-clock replay.

Automated tests: full shared gate passed **1,198 tests, 96.16% branch-aware
coverage**, Ruff, strict mypy on 144 files, secret scan, configuration checks and
mapping audit. Saved foundation, finance, bot and research replay baselines passed.
Final package build and fresh installed-wheel replay/config/live-rejection smoke
passed. Pinned cfn-lint 1.57.1 passed without calling CloudFormation.

Replay/failure tests: committed-prefix recovery after abrupt process exit during
an uncommitted transaction; contention, tampering, corrupt chains, oversized
records, timestamp ordering, duplicate IDs, low disk reserve, archive traversal,
checksums, corrupt restored exports and multi-feed cancellation. Original and
backup captured inputs produce equal blocked decision digests. Synthetic tests
cover authenticated response schemas, projection changes, incomplete pagination,
rate limits, clock skew and public identity mismatch. No account bodies or secrets
were saved or displayed.

Actual live evidence: 15 configured minutes on AL-02 Democratic produced 1,062
canonical events and 405 blocked decisions across 15 segments; a three-minute
AL-02 Democratic/Republican run produced 470 events and 179 blocked decisions.
All segment backup replays matched, both runs had zero connection failures and
zero orders. Polymarket required 164 and 78 resnapshots respectively: these are
unreconciled coverage gaps, not readiness. Configured duration excludes bootstrap
and local verification overhead. Kalshi source times were often 12–16 ms ahead
of local receipt; timestamps remain unchanged and future data fails freshness.

A final 60-second run after AWS session renewal verified the periodic evaluator:
110 events, 75 blocked decisions, equal restored replay. It also recorded two
Susquehanna connection failures and 13 Polymarket resnapshots. The account probe
initially reported a network-unavailable error. A retry confirmed enrollment
and active tournament status, with zero orders/fills/positions; changing history
checkpoints prevented reconciliation. Failures stay visible; this run cannot be
presented as healthy sustained operation.

Known risks/limitations: journals contain canonical evidence, not original
sanitized wire frames; hashes do not authenticate source provenance. At most four
contracts per process, with a process-local shared read limiter; concurrent
workers sharing a key need a cross-process budget. Fresh identities/public rules
were checked for only two contracts; scoped Susquehanna settlement text and
semantic equivalence remain unverified, zero mappings are approved. Real account
atomic checkpoint/economic ledger proof, full configuration/model loading and
sustained learning remain unfinished. Heartbeat means durable segment completion,
not feed health. Infrastructure and supervision are locally validated review
artifacts; Linux, remote backup, clock and visible alert acceptance are pending.

Specific questions for your personal code review: are the storage failure and
restore boundaries clear? Is hypothetical account state unmistakably separated
from real reconciliation? Are clock skew, resnapshot gaps and rule approval
limitations represented honestly?

Work continuing while review is pending: source recording, feed recovery,
account proof, rule validation, configuration and coverage expansion. Actions
remaining blocked: infrastructure deployment, public service exposure, mapping
activation requiring review, all live orders and external-venue execution. Your
review of this checkpoint does not authorize any of those actions.

Review outcome: the user personally reviewed and accepted this checkpoint on
2026-10-01 ("i reviewd itm its good"). This accepts the stated limitations and
does not approve deployment, mapping activation or live orders.
