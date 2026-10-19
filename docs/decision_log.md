# Decision log

## 2026-09-29 — D001: reproducible offline foundation

Use Python 3.13.15 and uv 0.12.20, both pinned. Keep runtime dependencies empty;
use standard-library TOML, frozen dataclasses, decimal arithmetic, and JSON.
Development dependencies are resolved once into a hash-bearing lockfile. Choose
this over introducing an async framework or live adapter before domain contracts
and replay are established. The installed system Python 3.11.9 is only used to
bootstrap uv; application checks use the pinned isolated interpreter.

## 2026-09-29 — D002: Phase 0 has no submission capability

RESEARCH extends the specification's mode enum to retain `.env.example`
compatibility. CANARY and LIVE parse as known modes but are rejected at the
configuration boundary. Both exposure caps must equal decimal zero. No credential
loader or order client is implemented, and no environment flag grants authority.
Implement real risk limits only with the later risk checkpoint and approval gates.

## 2026-09-29 — D003: preserve the mapping snapshot and its provenance

Leave the original JSON/CSV unchanged; audit them and identify them by byte hashes.
The specification permits all 224 direct mappings after fresh validation; the
older report/registry marks four control legs for manual review. Preserve that
research flag without silently narrowing or expanding the specification's future
live policy. Every mapping currently has zero live authority. Do not infer contract
identity from ticker spelling (including the unusual Kentucky `SENATELA` ticker).
Metadata/rule validation is a Phase 1 prerequisite, not a claim made by this audit.

## 2026-09-29 — D004: small offline checks before venue integration

Require strict typing, formatting/linting, property tests, an offline secret-boundary
scan, and coverage with branch measurement. The initial coverage floor is 90%.
CI also builds the artifact and audits locked third-party dependencies using public
advisory data. A successful foundation gate does not count as venue contract,
financial, account-recovery, shadow, or canary validation.

## 2026-09-29 — D005: canonical numeric/time scope

Store canonical binary prices as integer millionths and nonnegative whole shares
as signed-64-bit-bounded integers. Reject floats, implicit rounding, scientific
notation in decimal input, and unsupported precision. Exact notional construction
does not depend on ambient Decimal precision. These are internal representations;
each venue's tick size and quantity semantics must be verified in Phase 1. Future
fractional-quantity support requires an explicit reviewed domain extension.

Canonical quote events store UTC event and receipt time separately. Freshness
requires both ages within the configured bound and rejects future timestamps.
The foundation replay will inject evaluation time and produce observation/rejection
diagnostics only. Financial strategies and executable order intents remain Phase 2.

## 2026-09-29 — D006: build/CI verification scope

Run the same offline gate locally and in the checked-in GitHub workflow. Pin
third-party Actions by commit, with dependency-update configuration. No remote CI
success is claimed before a push/workflow run. Test the built wheel separately in
a temporary environment with no runtime dependencies, out of the source directory.
Keep dependency advisory requests separate from offline tests; public advisory
availability is required for that networked gate and never silently skipped in CI.

Tooling references checked during implementation:
[uv locking/syncing](https://docs.astral.sh/uv/concepts/projects/sync/),
[uv CI integration](https://docs.astral.sh/uv/guides/integration/github/), and
[Hypothesis settings](https://hypothesis.readthedocs.io/en/latest/reference/api.html#hypothesis.settings).

## 2026-09-29 — D007: replay deduplication identity is stream-scoped

An upstream replay event ID is not assumed globally unique. Deduplicate only
within `(venue, venue_market_id, event_id)`; preserve same-stream identical
retransmissions as idempotent, and reject conflicting duplicates within that
scope. Equal raw IDs from distinct venues or markets are independent events.
Because this changes deterministic replay output metadata, increment the replay
implementation version and refresh the saved result digest. Regression tests
cover collisions across venues and markets.

## 2026-09-29 — D008: public-data preparation remains offline

Phase 1 begins with official-doc-backed fixtures and pure parsers, not live
connections. Kalshi WebSocket authentication is a future read-only setup gate;
Polymarket public book data remains unauthenticated and distinct from private
user/order channels. Retain venue fractional sizes exactly at adapter boundaries
until a reviewed domain representation exists; never round into whole shares.
Details and source links are in `docs/api-readiness.md`.

## 2026-09-29 — D010: invalidate Polymarket books on undocumented price changes

Parse public REST snapshots and market-channel full-book events into the same
exact-decimal contract, with explicit outcome-token identity and best quotes
computed from levels. Do not apply `price_change` events to local depth: the
public schema does not specify size-change semantics or a sequence cursor.
Invalidate only the affected token and wait for a new full book event. This is
an offline state contract, not a live reconnection implementation.

## 2026-09-29 — D011: canonical state is exposed only while synchronized

Fold canonical full-quote observations by `(venue, venue_market_id)`. A full,
healthy snapshot restores a stream; updates require a contiguous sequence and
stable canonical market identity. A gap, unhealthy update, or conflicting
duplicate invalidates the stream until a replacement snapshot arrives. Freshness
is checked only when queried with explicit caller time. This state fold does not
claim venue transport recovery or sequence-scope verification.

## 2026-09-29 — D012: authenticated Susquehanna reads stay transport-free

Base the read-only parser boundary on the current official OpenAPI contract:
market discovery is tournament-scoped, positions may fail closed when a held
exchange lacks valuation, and the account response contains profile information
unneeded by the strategy. Parse only the scoped market/position projections and
retain only account balance; do not persist profile fields. Authentication is
documented as API-key bearer authentication, but credential handling and HTTP
transport remain out of this offline checkpoint. Never access administrator-only
routes from the participant adapter.

## 2026-09-29 — D013: preserve venue depth through canonical quote normalization

Canonical top-of-book state now carries venue sizes as bounded `Decimal`,
separate from the foundation replay's whole-share `Quantity`. Normalize Kalshi
and Polymarket best executable prices without rounding; reject venue prices
that cannot be represented at canonical millionth precision. Polymarket has no
documented sequence in the reviewed book schema, so full books are snapshots,
not sequenced deltas. Do not call this an end-to-end three-venue data plane until
Susquehanna timestamp semantics, mappings, and all venue recovery are verified.

## 2026-09-29 — D014: initial reference blend is a configurable research estimate

MICRO-FINANCE-01 uses executable top-of-book midpoint per reference venue and
combines venue estimates in log-odds space. Initial source weight is
`min(bid_depth, ask_depth) * exp(-max(event_age, receipt_age)/tau) * reliability /
((spread/2)^2 + epsilon)`. The liquidity proxy, half-spread uncertainty proxy,
age decay, regularizer, reliability multipliers, and Decimal precision are
explicit required fields of an immutable typed configuration; there are no
module-level model defaults. Only healthy, fresh, uncrossed Kalshi and
Polymarket quotes for the same canonical market with nonzero top depth qualify.
This is an uncalibrated research midpoint blend, not executable value, an edge,
or a recommendation. It excludes Susquehanna and does not perform sizing or
trading.

## 2026-09-29 — D009: Kalshi state is parsed without a live transport

Keep discovery parsing and book state application pure and offline. Preserve
fixed-point venue sizes as `Decimal`; derive executable YES ask from the
complement of the best NO bid. Reject malformed/duplicate levels, crossed
books, market/subscription mismatch, and sequence gaps without changing the
prior state. Current code assumes one market per subscription for its
contiguous-sequence fold; confirm sequence scope and implement documented
resnapshot recovery before any live connection. The fixture and tests do not
prove live compatibility; see `docs/api-readiness.md`.

## 2026-09-29 — D015: uncertainty and executable edges remain diagnostic

Apply the specification's max-of-penalties uncertainty form using weighted
reference spread, source disagreement, normalized staleness, an explicit
mapping penalty, and an uncertainty floor/cap. Calculate Susquehanna YES/NO
edges from executable asks, explicit per-contract costs, and an uncertainty
charge. Require reference, uncertainty, and target observations to share both
canonical market and evaluation time; require fresh healthy Susquehanna target
state and an explicit mapping-approval input. The approval input is a pure
calculation gate only; it does not approve any entry in the mapping registry or
grant live authority. Complete-set checks report guaranteed payoff only after
the caller verifies the binary complement relationship. No sizing, strategy
selection, order intent, or execution path is added.

## 2026-09-30 — D016: raise aggregate coverage floor to 95 percent

Per the user's explicit instruction, raise the branch-aware project coverage
gate from 90% to 95%. This supersedes the initial 90% floor described in the
project specification; `pyproject.toml` is the executable gate. Add meaningful
tests for uncovered behavior rather than weakening or excluding coverage.

## 2026-09-30 — D017: opportunity detectors emit research-only candidates

Use a shared typed candidate containing required legs, per-unit net edge,
scenario payoffs, capacity, invalidation, assumptions, and evidence IDs. A
detector cannot emit shadow/canary/live authority. Structural claims require
caller-verified payoff relationships; a multi-leg payoff is not marked guaranteed
unless the caller supplies an atomic-or-bounded legging assumption. Relative
value uses an external midpoint only as a diagnostic, never as an executable
hedge. Market-making and stale-quote edges remain conditional on uncalibrated
fair values and fill assumptions. The detectors do not create order intents.

## 2026-09-30 — D018: hypothesis status changes require recorded research gates

Keep hypotheses immutable and versioned; rank research ideas with the explicit
per-unit edge × fill probability × capacity × confidence score less execution,
complexity, correlation, and warning penalties. Look-ahead, multiple-testing,
and low-sample warnings remain visible. Shadow transitions require out-of-sample,
leakage, and sample evidence; canary/live transitions additionally require a
reviewed macro checkpoint, verified risk controls, and explicit authorization
flags. The flags are declarative caller input, not secure proof of user approval;
no production component consumes this registry, and no detector is promoted.
Rejected/retired hypotheses retain a reason and cannot be reactivated.

## 2026-09-30 — D019: maker size is proposed, and partial fills are explicit

Market-making candidate capacity is the caller's proposed order size; unrelated
current top-of-book depth does not prove capacity at the new quote price. The
research score applies a fixed 0.25 penalty when any leakage/multiple-testing/
sample warning is present; it is a prioritization heuristic, not a learned
parameter or evidence of profit. Multi-leg detectors include unmatched-leg loss
scenarios unless atomic execution or an explicit bounded-legging assumption is
declared. Those relationship/legging booleans are caller assertions that still
require future validation against current rules and executable venue behavior.

## 2026-09-30 — D020: initial risk gate rejects instead of silently resizing

For MICRO-RISK-01, measure a binary buy's worst-case loss as its exact price ×
whole-share quantity. Evaluate the order cap, cumulative exposure for its
canonical contract, and post-reservation free-balance floor independently; report
all violated controls and reject without mutating the input snapshot. This gate
does not size/resize, reserve persistently, combine correlated contracts, or
authorize submission. Portfolio scenario and kill-switch behavior remain later
work.

## 2026-09-30 — D021: immutable risk inputs and closed numeric result bounds

Require actual tuples at risk collection boundaries rather than accepting arbitrary
iterables: validation must neither consume exposure records nor retain mutable
caller-owned containers. The supported amount range needs 37 coefficient digits
(19 integer and 18 fractional places); share this bound across inputs and decisions.
Compute sums and differences with an explicit 50-digit Decimal context, independent
of caller settings. A sum beyond the maximum permitted contract exposure rejects
the request and returns unchanged state rather than constructing an oversized result.

## 2026-09-30 — D022: portfolio hard loss uses explicit joint outcomes

Assess gross binary-position cost conservatively by default, but calculate hard
portfolio downside from caller-supplied joint YES/NO outcome scenarios so valid
hedges are not double-counted. Scenario-space completeness and group assignments
are explicit caller declarations and absence of verified scenarios fails closed.
Group membership is never inferred from ticker text or market identity. The pure
assessor can include one proposed position without mutating the current snapshot;
it cannot reserve capital, operate a kill switch, or submit an order.

## 2026-09-30 — D023: decision evidence must persist before research intent

Decision timing requires every prerequisite as explicit evidence, a strategy
edge floor, distinct qualifying snapshots and a configured persistence duration;
it also debounces subsequent intent records. Missing prerequisites reset the
streak. Maker/taker selection compares post-depth executable edge and displayed
capacity, otherwise preferring a resting maker only with stable fair value and
sufficient modeled edge. Resting-order logic returns cancellation reasons only.
These inputs and recommendations are caller-supplied diagnostics; the generated
intent is explicitly non-submitting and carries no execution authority.

## 2026-09-30 — D024: decision policy emits research proposals only

Represent temporal decision gates and maker/taker preference as pure typed
functions over immutable evidence. Require healthy inputs, mapping/payoff
verification, stable valuation, portfolio and depth acceptance, no conflicting
order, and a complete execution plan before a non-submitting proposal can emerge.
Persistence counts distinct observations; a missing prerequisite or weak edge
breaks the streak, and a successful proposal starts the configured debounce.
Cancellation checks return reasons for an external controller to interpret;
there is no venue command or order lifecycle here.

## 2026-10-01 — D026: financial pipeline composes pure gates, never execution

Connect synchronized canonical quotes to the existing Kalshi/Polymarket
reference blend, uncertainty estimate, Susquehanna executable edges, configured
maker/taker heuristic, order and portfolio risk evaluators, and timing gate.
Use the requested whole-share quantity without resizing. A proposal exists only
when every precondition and both risk checks pass; it carries the checks and
formula inputs used. Market mapping approval, scenario completeness, sizing,
group classification, account snapshots, and maker stability are caller-supplied
and are not trusted authority services. The pipeline has no adapter calls and
all proposal records remain permanently non-submitting.

## 2026-10-01 — D027: fill simulation is explicit evidence, not execution

Simulated fills require a fresh, healthy Susquehanna quote and an explicit
optimistic or conservative queue model. Marketable depth and post-placement
trade/queue evidence are inputs to a deterministic whole-share result; fractional
volume is floored, never rounded up. Maker limits crossing the book are recorded
as taker fills. Fill quantities and exact cost reconcile, but the result does
not mutate a durable portfolio or authorize an order.

## 2026-09-30 — D025: review fixes preserve immutable and deterministic state

Reject mutable or consumable collections at research/risk boundaries. Registry
registration validates the new research entry while preserving existing validated
transitions. Fixed Decimal contexts prevent caller precision or trap settings
from changing financial results; ranking uses exact sign copying. Candidate
identity version 2 hashes all material output fields and input evidence, permitting
full-length source identifiers and distinguishing updated reference observations.
For multi-leg complete sets, all-losing-legs-filled scenarios bound unmatched
loss without exponential enumeration.

Configured concentration kinds require coverage for every portfolio market;
assigned groups without caps fail closed. Unconfigured kinds are not implicitly
claimed as controlled. Timing stores the beginning of a qualifying streak and
latest observation separately from the bounded count window, preserving continuity
and ordering through resets. The edge floor is strict as specified in section
10.5. Negative edges are valid evidence that rejects, not malformed input. Timing
history remains per stream, with immutable startup policy and no durable state.

## 2026-10-01 — D028: semantic review of the financial pipeline and fills

The pipeline fails closed without fresh, explicitly reconciled account evidence,
on understated existing contract exposure, ambiguous venue identities, or excess
reference disagreement. A caller assertion is still not a reconciliation service.
Requested size must fit fractional Kelly using configured gamma (research default
0.25), the uncertainty-adjusted net edge, total unit cost, equity, and already
allocated contract stake. Oversized requests reject rather than silently resize.
Execution-cost allowances are conservatively reserved in cash, contract exposure,
and portfolio scenario loss; exact share cost remains separate in fill simulation.

Every proposed trade carries the common research OpportunityCandidate and source
evidence IDs before risk screening. Decision edges round down to 18 fractional
places; aggregate cost allowances round up. Explicit Decimal context isolates the
pipeline and fill queue subtraction from caller settings. Persistence is scoped
to side, style, and size as well as market/strategy; changing the proposed action
resets its streak but preserves the market/strategy debounce and time watermark.

Simulated orders bind canonical market, venue market ID, and placement time.
Resting-volume evidence binds order ID and an observation time between placement
and evaluation. It remains an asserted eligible-volume model, not measured queue
position. Partial fills floor volume, and result status, quantities, price, and
purchase cost must reconcile. No mutable ledger, fee posting, consumption of book
depth across orders, or live submission is introduced. The original finance-v1
fixture is preserved; finance-v2 records corrected all-in risk loss of 5.10 rather
than 5.00 for ten shares at 0.50 with a 0.01 per-share cost allowance.


## 2026-10-01 — D029: uncertain order submission cannot be retried blindly

The lifecycle reducer is pure and accepts explicit order events only. A submit
or cancel timeout becomes `UNKNOWN`; a missing venue lookup keeps it unknown.
No replacement or resubmission is permitted from unresolved states. A matching
venue snapshot may resolve the record, while conflicting identities or
quantities fail closed into reconciliation. This module carries no network,
credential, persistence, or order-submission code.

## 2026-10-01 — D030: Susquehanna retries are scoped by logical request identity

The official API Reference requires `idempotencyKey` on single-order placement;
retrying the same key with the same resolved payload replays the original
result, while reusing the key with a changed payload conflicts. A 502
`ORDER_STATUS_UNKNOWN` can mean the engine accepted the order without timely
confirmation. Cancellation is a separate non-idempotent request whose race or
timeout must be resolved by order/fill reads. The implementation encodes only
the documented request contract behind an offline fake transport; it has no
authentication, real networking, automatic retries, or live use.

## 2026-10-01 — D031: preserve fill identity and cancellation intent

Partial fills during cancellation preserve CANCEL_REQUESTED until cancellation
confirmation, timeout, or a full fill. Each fill carries a stable identity and
positive exact quantity; identical redelivery is a no-op, while a conflicting
quantity fails closed. Reconciliation requires a complete immutable fill ledger
that includes all previously observed fills unchanged and never decreases the
cumulative quantity. Terminal mismatch provenance survives absent lookup results
and prevents reconciliation from reopening a confirmed closed order. Such a
conflict stays unresolved for explicit investigation. These are in-memory pure
invariants; persistence and fresh authoritative lookup belong to MICRO-EXEC-03.

The API's idempotent replay capability does not relax PROJECT_SPEC 12.8:
authoritative lookup precedes retry after an uncertain outcome. Fake-server
scenarios demonstrate that ordering without introducing production transport.

## 2026-10-01 — D032: snapshot identity and simulation scope

Snapshot position identity includes contract side. Collections normalize by
stable IDs so delivery ordering does not change recovery or reconciliation.
Observed snapshots cannot predate expected evidence, and two different snapshots
at the same capture time require investigation rather than silently replacing
one another. Decimal values remain exact at serialization boundaries; SQLite
sidecars are private runtime files.

The bot prototype accepts only a flat unencumbered starting account and computes
gross scenario P&L. It rejects existing holdings rather than dropping them from
its output. Posting execution fees/allowances and carrying state across recorded
steps remain required before net strategy P&L or MACRO-SIM-01 completion can be
claimed. No project requirement or live-execution gate is relaxed.

## 2026-10-01 — D033: recorded simulation accounting and recovery

Recorded replay owns cash and unsettled holdings across all decisions. Settlement
requires explicit recorded outcome evidence; it is never assumed immediately
after a fill. Entry fees debit cash, settlement fees reserve free balance and debit
cash at settlement. Combined fees must fit the financial pipeline's configured
cost allowance. Filled book depth cannot be consumed again until a new quote
identity arrives. Simulated taker remainders are cancelled, not left ambiguously
pending. Maker intents wait until resting-flow evidence is integrated.

Restart is full deterministic replay of immutable input with idempotent append of
account snapshots; it is not account-only restoration of timing or market state.
Both policy and canonical recording hashes identify a result. Snapshot source IDs
hash event identity to keep bounded storage keys without discarding provenance
from the in-memory result. Unsettled positions suppress final realized P&L.
Usable executable-side quote marks determine drawdown; missing intervals are not
interpolated. Synthetic cost parameters are explicit research inputs, not venue
fee schedules. No API contract or execution authorization is changed.

## 2026-10-01 — D034: replay timing requires new market evidence

A new evaluate event is not a new quote snapshot. Recorded replay derives timing
observation identity from the canonical market streams, so repeated evaluations
cannot fabricate persistence or resubmit from unchanged evidence. A disconnected,
unsynchronized, missing, or stale prerequisite breaks the evidence streak while
retaining the last-intent time for debounce. Configuration hashing includes the
kill switch because it affects decisions even though account balances and
positions are rebuilt dynamically. Synthetic fees and initial cash use bounded
Decimal inputs before arithmetic. The corrected baseline intentionally removes
one purchase that had been triggered by repeated evaluation of the same quotes.

## 2026-10-01 — D035: research lineage is evidence, not trading authority

Recorded research retains the actual financial decision trace rather than
reconstructing its fair probability after execution. Attribution accepts one
terminal simulated fill result per order; conflicting or differently identified
duplicates fail closed. This is not an incremental live-fill ledger. YES markouts
use executable bids; NO markouts use complemented asks, with fresh healthy quotes
and sufficient recorded liquidation depth. Fees, measurement windows, rounding,
policy parameters and dataset identities enter the research artifact hash.

Portfolio equity marks require aggregate held quantity to fit remaining recorded
depth. Missing marks are counted, never interpolated. Champion/challenger drawdown
differences are unavailable when either replay has missing equity marks; the
simulator's marked drawdown remains a partial-observation statistic.

Frozen models must precede evaluation; lead-lag evaluation purges labels crossing
the training boundary and enforces embargo. Correlation is not causal evidence,
training timestamps are caller assertions, and sparse synthetic samples cannot
establish profitability. Proposal capacity describes observed dataset fills, not
daily capacity. Rejected mechanisms remain suppressed in the supplied registry.
Research artifacts are checksum-addressed, atomic, public summaries; checksums do
not authenticate provenance. No automatic promotion, production model mutation,
venue transport, credential access or execution authorization is introduced.

## 2026-10-01 — D036: research availability and policy provenance

Offline measurements cannot observe a quote before its recorded event becomes
available to replay, even if wire receipt was earlier. Research quote copies use
that availability time for markout and lead-lag joins; source records are preserved
unchanged, and artifacts identify the measurement-clock convention.

Shared challenger risk includes per-contract cost reservations. Hypothesis version
identity includes dataset and minimum-sample policy because changing that policy
changes confidence and warning semantics. Terminal rejection suppression still
uses stable hypothesis identity across versions. These corrections do not grant
promotion or execution authority.

## 2026-10-01 — D037: public research inputs do not relax execution limits

Offline starting cash, synthetic fees, queue assumptions and measurement windows
have a separate strict, bounded public TOML configuration. Its hash is distinct
from the application configuration; it cannot change zero live exposure caps.
The application bridge accepts a validated frozen model, never an executable
Python module or test helper loaded by user-supplied path. It permits research,
backtest and replay modes only. A general serialized policy/model loader remains
unfinished; no production parameter integration is implied.

Artifact inspection is read-only and displays only the verified digest and fixed
research-only envelope. It does not echo arbitrary artifact content or claim
provenance authentication, full schema validation or promotion eligibility.


## 2026-10-01 — D038: user-delegated MACRO-LEARN-01 review

The user explicitly instructed Codex to perform the pending review on their
behalf. This later instruction supersedes the personal-review requirement for
MACRO-LEARN-01 only. Record the reviewer as Codex by user delegation and accept
the offline capability with documented limitations. Do not interpret delegation
as personal code inspection, approval of other pending checkpoints, model
promotion, live orders, canary trading, credentials or infrastructure authorization.

## 2026-10-01 — D039: resume authorized reads without execution authority

The user requested live-data integration and shadow tests, explicitly excluding
infrastructure deployment and live orders, then identified the existing
Susquehanna credential in AWS Secrets Manager. This authorizes reading that
specific secret for scoped read-only venue requests; it does not authorize secret
creation, deployment, private reference-venue trading or any order endpoint.
Keep the credential in memory, never copy it into `.env`, log it, or persist raw
account responses. GET-only route allowlists and redirect rejection enforce the
transport boundary. The shadow bridge forces mappings unapproved even if a
caller supplies an approved synthetic template.

## 2026-10-01 — D040: distinguish engine capture freshness from polling receipt

Current official Susquehanna BookVersion defines engine capture clock and last
applied event version. Use the capture timestamp for source freshness only when
present on an open market; null or legacy versions remain degraded. Preserve
version in the adapter DTO; polling snapshots do not require a contiguous delta
sequence. A fresh parsed book is not mapping/rule approval, account reconciliation,
or trading authority. A short blocked-input smoke test cannot satisfy the
sustained whole-system MACRO-SHADOW-01 checkpoint. Public 403 responses remain
unusable data and must not trigger a credential or endpoint-scope expansion.


## 2026-10-01 — D041: authenticated market-data pilots remain bounded and read-only

The user explicitly authorized the existing Kalshi and Susquehanna secret fields
for market WebSockets. Store only public secret/profile/Region references in
configuration; retrieve values in memory, hide repr and wire logs, and reject
redirects. Susquehanna's documented realtime-token POST is allowed for market
subscription; order-creation POSTs remain unavailable. Subscribe to tournament
market data only, without personal order/fill channels.

Use Kalshi's officially documented shared production host after the primary
production hostname returned 403. No silent runtime host fallback. Preserve
missing source time as degraded rather than assigning fresh source time from
local receipt. Snapshot/subscribe success does not approve mappings or establish
sustained shadow readiness. The user authorized a tested checkpoint branch/PR
push; this does not authorize merging, deployment or live execution.


## 2026-10-01 — D042: public Polymarket stream with conservative depth recovery

Use only the documented public CLOB market endpoint, without private credentials
or trading. Fresh Gamma metadata establishes explicit outcome token orientation;
metadata checks do not approve cross-venue rules. Identify the public HTTP client
as Susqali, preserving redirect rejection and route allowlists.

Treat raw event_type frames separately from SDK topic/type/payload envelopes.
Live price_changes may contain both verified outcome tokens. Ignore known
sibling-only book-irrelevant events, reject unknown scope, and resubscribe for a
full YES book on relevant changes. Do not guess size semantics or claim continuous
healthy depth during recovery. Limit resnapshot churn and stop on metadata/tick/
settlement changes. Optional feature broadcasts are disabled after observing an
unrelated condition; identity checks are retained. No execution or deployment
authority is added by a three-venue subscription or checkpoint push.

## 2026-10-01 — D043: durable canonical capture does not grant live authority

Retain exact source and receipt clocks, canonical quotes, disconnects and periodic
real-clock evaluations in a hash-chained FULL-synchronous SQLite journal. Commit
before delivering capture success, verify backup and replay equality, and stop all
feeds on a storage failure. A later evaluation can observe clock-skewed data only
when actual time catches up; never rewrite source time. Original wire capture is
still separate unfinished work. SHA-256 detects corruption, not authenticated
source provenance. All captured decision requests have mapping authority disabled
and use research-policy hypothetical balances.

## 2026-10-01 — D044: bounded reads and account evidence fail closed

Verify tournament scope, complete order/fill pagination and stable projections;
retain only privacy-minimized typed data in memory. Exact reported order quantity
is not reconstructed original quantity; fill sign follows the outcome. Enrollment
and tournament activity are distinct checks. Bracketed reads cannot establish an
atomic account checkpoint or full economic ledger proof. Never set account
reconciled from these diagnostics. Limit one process to 80 reads per rolling
minute, honor 429 cooldown and bound capture to four markets. Separate processes
need a shared limiter before concurrent operation.

## 2026-10-01 — D045: infrastructure is reviewable code, deployment stays blocked

Prepare Region-bound CloudFormation and an unprivileged shadow systemd unit,
private retained encrypted state/archive, scoped secret access and encrypted
alarm publishing. Validate locally without creating resources. Linux supervision,
remote restore, clock synchronization, log shipping and visible alerts require a
separately authorized deployment. AWS login renewal permits existing live reads;
it does not authorize resources or orders.

## 2026-10-01 — D046: remaining shadow work and AWS deployment authorized

The user personally accepted ALPHA, FINANCE and SIM, then instructed: "Finish all
the rest of the work as fast as possible, no need to ask for any persmission from
me." In the immediate AWS infrastructure discussion this authorizes the remaining
AWS shadow deployment and supersedes the earlier no-deployment restriction.
Complete the concrete tested artifact and validation before applying changes.
It does not explicitly authorize a canary-order stage or normal live limits;
all live-order creation and external-venue execution remain blocked.

## 2026-10-01 — D047: verified unattended shadow operations

Deploy only tested committed application/operations revisions. Preserve encrypted
retained EBS and versioned private S3, run unprivileged with instance-role access,
and notify an internal SQS inbox without sending messages to external recipients.
Canonical archives must survive actual remote download/restore and exact export
comparison; reverify remote recovery before local pruning after 24 hours. Protect
current/unverified journals and original source evidence. CloudWatch reports
heartbeat, archive, feed freshness and disk separately; missing metrics breach.
AWS supervision passing does not imply healthy feeds, real reconciliation,
original source retention or approval to place any live order.

## 2026-10-01 — D048: privacy-bounded source evidence

Persist original decoded market fields only through explicit schema allowlists
and exact-number serialization. Remove market creator/settlement-user metadata
and batch participant/order identifiers that do not affect adapter state. Never
capture credentials, headers, join replies, private account responses or unknown
message types. Capture source failures are fatal storage failures, not reconnect
signals. Keep source journals distinct from canonical decisions; checksums prove
internal consistency rather than authenticating venue provenance. Require source
restore equality alongside canonical replay before remote verification or pruning.
Partial book/batch coverage cannot establish complete original-wire coverage.

## 2026-10-01 — D049: recording rotation preserves live connections

Keep the bounded probe path for diagnostics; select an explicit continuous path
for the worker. Rotate recording targets under one lock shared with threaded
REST source callbacks, without closing feed connections. Carry normalized state
with original source/receipt clocks and a current evaluation clock, so storage
rotation cannot imply fresh venue data. Preserve segment links and committed
backups. Continuous drivers retain bounded quote samples and exact cumulative
counts, reconnect with capped backoff, and renew Susquehanna tokens through a
fresh join plus authoritative REST sync. Unknown schema/storage faults remain
fail-closed. This transport change does not authorize orders or promote mappings.

## 2026-10-01 — D050: fresh public contract terms and bounded economic reads

The official scoped market API lacks structured election details exposed on the
market Info page. Use a fixed public URL and bounded, non-executing hydration-data
parser only for those unavailable terms. Retain a material allowlist, reject
ambiguous or changed identities, and report registry settlement-clock mutation.
Do not infer a full resolution-source clause or approval from a checksum.

Recognize a single exact OPENING_BALANCE seed deposit as account initialization,
without equating bracketed observations with atomic reconciliation. Optional
parallel view reads share a locked rate budget, finish before the next round and
retain sequential pagination plus outer cash brackets. Preserve well-formed
Kalshi gap frames as evidence before invalidation; they never become usable quotes.
The user's request for live trading as soon as possible prioritizes this work;
canary order creation still requires its explicit stage approval and passed gates.

## 2026-10-01 — D051: replay uses saved research policy, not current defaults

Configure reference, uncertainty, edge and timing in strict public TOML with exact
Decimal strings. Preserve explicit schema-1 migration defaults. Financial risk,
mapping and account gates remain outside this research policy. Mark the estimator
uncalibrated rather than claiming fitted or verified training provenance.

Archive a complete bounded public policy snapshot, its configuration hash, the
replay digest and prior-segment link. On restore, reconstruct the snapshot and
require the original decision digest; do not silently replay old data with today's
policy. Never archive arbitrary diagnostics or account data as context. Policy
hashes prove internal consistency, not venue provenance or genuine model training.
Legacy archives without policy context keep that limitation. Select application
and maintenance from one committed release and wait for existing maintenance
before switching. No canary authorization follows from these changes.

## 2026-10-01 — D052: projection progress is not an account mutation

Current official API docs define projectedThroughSequence as the newest engine
event reflected by reporting views. Compare complete own order/fill rows across
repeated reads and require checkpoint nonregression; differing checkpoints are
separate diagnostics, not proof of changed own rows. Retain conservative paging
checks. This corrects an unnecessarily restrictive diagnostic comparison.

Refine D044's atomic-witness limitation only for an explicit, independently
reconstructed initial flat account: one complete exact opening deposit, stable
cash, no orders/fills/positions or collateral, timely repeated reads and exact
persisted recovery. Record reconciliation_scope=flat_seed_only. All traded or
otherwise active accounts still require full economic ledger reconciliation.
Default probes remain diagnostic and no order-stage authorization is inferred.

## 2026-10-01 — D053: authoritative depth refresh on the existing public socket

Use bounded public REST snapshots to repair uncertain Polymarket incremental
depth without repeatedly reconnecting continuous capture. Require identity and
nonregressing hint/book timestamps, invalidate during recovery, coalesce pending
hints and retain source snapshots. No assumption about nonzero delta assignment
semantics is required. Thin-market timestamp staleness remains visible.
Official documentation checked: https://docs.polymarket.com/api-reference/market-data/get-order-book
and https://docs.polymarket.com/api-reference/rate-limits; the market WebSocket
schema was checked against https://raw.githubusercontent.com/Polymarket/agent-skills/main/websocket.md.
This does not approve mappings, model calibration or order submission.

## 2026-10-01 — D054: record recovery hints and bound reporting lag

Retain only validated public price-change and best-bid/ask schema fields in the
source chain. Do not archive arbitrary controls or private envelopes. Authoritative
REST older than pending hints is evidence of incomplete recovery, not a fresh
quote: keep the book invalid, coalesce hints, retry at one read per second and
reconnect after a five-second unresolved recovery window. Do not infer that the
one observed cda6ed2 reconnect was caused by reporting lag; its cause is unconfirmed.

## 2026-10-01 — D055: retain economic links and validate order scope

Current official OpenAPI Order includes tournamentId. Read it explicitly and
reject orders outside the requested tournament; never interpret global scope
as the enrolled tournament. Preserve financial contract/component links and
settlement metadata for independent ledger reconstruction, without profile or
display fields. Do not equate current reported quantity with the original
submission: engine reductions, executable remainders and legacy discarded
remainders prevent that inference. Require persisted submission evidence and
complete exact lifecycle totals before resolving UNKNOWN. This is read-boundary
work, with no new live authority. Source: https://sig.thesuper.market/api/v1/docs
(current OpenAPI SHA256 8c1e510af1c13f03796359cab4facddb0ac073587c7ebb80662ab4a8405c859c).

## 2026-10-01 — D056: independent purchase proof without lifecycle authority

Implement the supported completed one-side BUY accounting path first. Require
complete stable scoped history, one exact opening deposit, corroborating economic
trade fingerprints and fill-derived cash/position cost. Official fill prices are
YES-denominated; NO effective cost is the complement. Economic transaction price
denomination is not explicit, so corroborate against the documented fill value
or complement and reject ambiguous matches rather than assuming its meaning.
Source: https://sig.thesuper.market/api/v1/docs (current OpenAPI digest in D055).

Keep purchase proof diagnostic and private: persist normalized snapshots only,
never erase unresolved local orders, and never mark full account reconciliation
or grant execution authority. Sells, netting, settlements, fees, collateral,
immutable event-history validation and full order lifecycle require subsequent
work. Nonflat validation so far is synthetic, not a live trade experiment.

## 2026-10-01 — D057: scoped exact lifecycle reads remain diagnostic

Use documented GET /orders/{id} and GET /orders/{id}/fills to corroborate complete
whole-order signed totals, rather than recovering original submission size from
reported remainder. Scope is response-validated because the order ID determines
context. Reject missing/transient/private errors, incomplete or changing pages,
unknown prices and inconsistent exact average arithmetic. Rounded averages that
cannot exactly corroborate the fill sum remain conservatively unsupported.

A read witness alone has no execution authority and does not classify closed
orders as cancelled. Durable original intent and complete lifecycle/account
linkage are still required to resolve UNKNOWN. Official source freshly retrieved:
https://sig.thesuper.market/api/v1/docs (canonical SHA256
1ff4d172baa9f575810cd36c43743b5ba80c2499e0b9d2388948cfdb2cf814a4).

## 2026-10-01 — D058: write-ahead original commands and conservative known-ID recovery

Durably register full scoped commands and immutable idempotency payloads before
recording SUBMITTED. Replay an append-only private transactional journal rather
than treating a recovered reported remainder as original size. Persist normalized
financial order witnesses so recovery decisions can be reproduced. Both new
registration and submission of previously prepared orders stop while any outcome
is unresolved. A recovered SUBMITTED/CANCEL_REQUESTED entry becomes UNKNOWN.

Only a previously recorded venue ID can bind read-only recovery to the original
command. Do not search by matching price/quantity when acknowledgement identity
is missing. Resolve supported BUY-limit whole-share open/fully-filled lifecycle
from fresh scoped complete history; never infer cancellation or expiry from a
closed partial or expired open flag. Portfolio account/reservations, missing-ID
responses and terminal witnesses remain subsequent work. No order authority,
live send/cancel transport or automatic retries are added. Current official API
semantics and documentation digest are recorded in D057.

Use verified FULL-sync WAL hash-chain records with replayed transition validation
and a 10,000-event cap for this bounded implementation. Checksums are corruption
detection, not an authenticated external anchor; suffix loss and production
scaling need separate operating controls. Caller risk provenance remains an
assertion and cannot grant live authority.

## 2026-10-01 — D059: exact receipt correlation, admitted size and terminal evidence

Recover lost acknowledgement identity from a success response associated with
the exact original idempotent request digest. The API documents identical-payload
replay before mutable preflight checks; response drift or different payload is a
conflict. Receipt identity remains UNKNOWN until authoritative scoped GETs match.
This implements receipt ingestion and fake testing, not a live POST retry.

Admission quantity is distinct from original requested quantity. Extend lifecycle
fill bounds with explicit accepted size; never infer it from reported remainder.
Retain legacy snapshot/replay encoding when admission is absent rather than
rewriting frozen baselines for an empty optional field. Include real admission
evidence in new snapshots and decision hashes.

Only confirmed matching cancellation plus fresh closed complete fills, explicit
SelfTradePrevented terminal response, or repeated scoped expired-filter membership
plus current order/fill evidence can explain partial terminal outcomes. Discard
private cancellation messages. GET absence, open flags and clocks alone do not
provide terminal proof. Original financial account/reservation authority remains
separate and unfinished. Official source: https://sig.thesuper.market/api/v1/docs
(canonical digest 1ff4d172baa9f575810cd36c43743b5ba80c2499e0b9d2388948cfdb2cf814a4).

## 2026-10-01 — D060: conservative linked purchase cash holds

Use original durable commands and admitted quantity evidence when joining scoped
account order/fill history. The independent opening-minus-purchases balance must
match reported tournament cash and positions exactly. Reserve verified open
remainder, but retain the full original limit notional for unsent, unresolved and
unverified rejected orders. Do not release terminal holds from order state alone;
require complete matching account evidence and explicit terminal proof. Reject
unknown venue activity, journal changes during reads, disappearing prior local
state and cash over-reservation.

The pure linked budget and persisted read-only diagnostic are not verified risk
admission or execution authority. Atomic admission and immutable economic-event
history remain separate work; mutable histories must not silently establish full
account reconciliation. Keep the prior closed-purchase API default fail closed.
Official schema source remains https://sig.thesuper.market/api/v1/docs, unchanged
canonical digest recorded in D059. No POST/DELETE order calls were made.

## 2026-10-01 — D061: financial history and account state commit atomically

A cash proof from mutable complete reads cannot establish historical immutability.
Retain normalized economic event identities and financial fields privately, and
require every future history to extend the prior set without revising or removing
any record. Commit the history with its account snapshot in one SQLite transaction
and revalidate every retained financial witness during startup recovery. Once
economic persistence starts, subsequent account writes cannot omit it. Preserve
source idempotency for the original pair even after newer observations.

Use canonical decimal strings to avoid binary floats and ambient rounding. This
bounded local corruption check is not an authenticated audit anchor. Atomic risk
admission and full economic activity support are still required before account
state can become production execution authority.

## 2026-10-01 — D062: admit cash atomically against retained linked account state

Require account and intent state in one private SQLite database before admitting
a BUY command. Under the write lock, verify the latest account revision, original
account checksum, immutable economic evidence, linked proof scope and journal
state agreement. Reject stale/future evidence, over-spend, order/gross caps,
unresolved outcomes and missing prior reservations. Persist full admission inputs
and recompute on replay; two decisions cannot reuse one observed account state.

Keep explicit fee holds until a supported economic ledger proves fee settlement
or refund. The one-side purchase proof does not supply that evidence, including
after terminal order recovery. Separate bounded cash admission from production
scenario risk, validated mappings, strategy promotion and live-stage permission.
Legacy diagnostic registration remains caller-asserted and cannot inherit verified
reservation evidence. No network order transport or live authority is added.

## 2026-10-01 — D063: align oneshot rate limiting with its timer cadence

Treat successful scheduled starts as consuming the systemd start-rate budget.
Use a 60-second/five-start window for one-minute maintenance rather than a
600-second/five-start window that periodically suppresses healthy archive/health
work. Keep the inactivity timer and oneshot timeout as separate protections.
Verify the configuration on the existing worker and retain fail-closed freshness
reporting; a successful archive/heartbeat is not feed or shadow acceptance.
Official source: https://raw.githubusercontent.com/systemd/systemd/main/man/systemd.unit.xml

Privacy tests must compare the representation contract rather than searching for
short numeric identifiers that can occur in an unrelated object address. This
changes the faulty assertion without loosening private DTO representations.

## 2026-10-01 — D064: prioritize the entire competition and today's first live run

The user explicitly rejected limiting the build to one market and requested a
live Susquehanna competition bot today. Prioritize full-catalog discovery,
shared subscriptions, the connected trading path and its immediate failure tests.
Defer broader research and polish. The date is a delivery target, not evidence
that account, feed, mapping or order controls have passed. Kalshi and Polymarket
remain reference venues. Initial spending-limit preferences were requested while
independent implementation continues; do not infer approval to increase risk.

The user selected 100 SUSQies per order and 1,000 total across all competition
markets for the first live run. Apply these as caps including positions,
outstanding orders and reserved costs. This does not authorize larger limits or
execution on reference venues. Launch still requires the connected path and its
operating checks to pass.

Watch all 237 registry contracts, including the 13 reference exceptions and four
control contracts. Monitoring does not approve those reference mappings. Four
registry rows lack an election date, so retain an unavailable canonical key rather
than silently inventing one. Existing selected-market capture retains its four
market limit until the shared collector is actually integrated and accepted.

## 2026-10-01 — D065: full-catalog pagination and per-topic stream recovery

Use documented cursor pagination with fixed tournament scope and a bounded read
budget. Reject duplicate IDs/exchanges, changing totals, cursor cycles and partial
termination. Current official API schema and authenticated first-page observation
include thumbnailUrl; validate and discard that display field while preserving
replay of earlier schema fixtures. Source: https://sig.thesuper.market/api/v1/docs

Share one token/credential and shard tournament market subscriptions into bounded
25-topic sockets. Keep receiving and heartbeating while REST bootstrap/recovery
waits. Maintain revisions separately for every topic. A gap remains latched until
REST recovery; later broadcasts cannot clear it. Discard a REST result when a new
gap arrives during that read. Preserve engine timestamps and never treat a quiet
book's new receipt time as a fresh engine observation. A bounded successful
subscription probe does not establish continuous capture or trading readiness.

## 2026-10-01 — D066: encode first-run caps and prohibit unsupported netting

Persist the user's 100/order and 1,000/combined SUSQie limits in a separate
immutable canary policy; retain at least 99,000 cash and propose one outstanding
order at a time. Loading this policy does not enable the phase-zero CLI or grant
order authority. Runtime enforcement of the outstanding-order limit still needs
to be connected. Reductions are allowed; larger limits or scope changes require
new approval. Include fees and remaining resting notional in spending checks.

The current account proof supports opening and accumulating one side through BUY
orders. A complementary BUY can close earlier lots through venue FIFO netting,
which that proof cannot reconcile. Therefore reject purchases opposite existing
positive inventory or a possibly executable opposite-side command before
registering them. Empty opposite inventory is harmless; terminal command history
alone does not block a new side after its account proof establishes zero exposure.
Do not trade first and discover unsupported accounting afterwards.

## 2026-10-01 — D067: isolate market read failures and report failed acceptance

Limit shared bootstrap/recovery REST concurrency to four. Retry transient read
failures at most three times with bounded backoff; invalidate the affected market
and preserve unrelated subscriptions. Schema/identity failures are permanent for
that invocation. Socket/message failures still invalidate their whole shard.
Report only fixed fault categories, never private exception messages. An incomplete
stream or mismatched catalogue must return a nonzero CLI exit status.

A fresh 30-second authenticated single-market probe initialized one book and
received two updates with no failures. Its message fields match the adapter.
This supports testing read recovery next; it does not establish full-market
acceptance or prove the cause of every earlier shard failure.

## 2026-10-01 — D068: enforce the canary order count inside durable admission

Carry the one-outstanding-order limit in the canary's typed cash limits and retain
it in each durable admission record. Count pending/reserved orders as outstanding,
not just venue-acknowledged orders. Enforce the count under the same database write
transaction as cash reservation. Terminal proved states release the count while
existing conservative cash holds remain. Replaying earlier records without an
order-count field preserves their prior policy; this does not silently authorize
new canary admissions without that limit. Trading submission remains unfinished.

## 2026-10-01 — D069: bounded catalogue startup retries

Retry a catalogue page at most three times on the transport's fixed
network_unavailable classification or HTTP 429/500/502/503/504. Preserve the same
cursor and already validated pages; retain transport rate budgeting and 429
cooldown. Backoff is one then two seconds. Other transport errors, authentication
failures, malformed metadata and identity inconsistencies remain immediate
failures. Exhaustion returns the fixed catalogue-unavailable classification.
This is read-only recovery, not permission to continue on incomplete metadata.

## 2026-10-01 — D070: leaderboard monitoring before rank-based sizing

The user approved monitoring first after discussing competition-aware risk.
Implement scoped all-time P&L standings, our API-provided rank, signed gaps to
first/prize cutoff and the configured trading deadline. Handle ties and unranked
accounts without invented performance. Retain private immutable replay inputs.
Use at most two rank-targeted pages rather than crawling the full board.

Current P&L standings, local receipt time and API rank do not establish final
settled wealth, backend freshness or an atomic multi-page snapshot. No confidence,
prize probability, risk multiplier, Kelly change or order authority is inferred.
The user's 100/order and 1,000 combined caps remain unchanged. Live trading tonight
remains the primary objective; this bounded monitoring addition is independent.

## 2026-10-01 — D071: maintain whole-market sockets through bounded bootstrap

Allow a whole-tournament read-only observation for up to 1,800 seconds, retaining
the 300-second default, shared read budget and token-expiry margin. A five-minute
window initialized only 85 of 237 books while subscriptions stayed healthy;
restarting every five minutes would repeatedly discard bootstrap progress.
Longer observation is not trading approval or proof of continuous unattended
operation. Count REST snapshots superseded by invalidations to distinguish race
repair from transport failures; preserve the existing fail-closed discard.

## 2026-10-01 — D072: uniquely claim each submission before transport

Add an injected submission coordinator, with no network implementation or CLI
entry point. Require an existing durable cash reservation and a caller-supplied
execution gate; the gate must enforce live-stage authority, approved strategy,
fresh mappings/feeds, scenario risk and kill switch. Cash admission does not
prove those facts. Every submission claim gets a unique source identifier and
uses the expected journal revision under the SQLite write lock. Replaying an
idempotent event source cannot grant two callers permission to send.

At claim time, reject changed account revisions and account evidence older than
five seconds. Recheck the gate, current journal and account freshness before
transport. Any post-claim exception or non-success/invalid response stays UNKNOWN
with its cash hold; never blindly retry or infer rejection from HTTP status.
A valid receipt binds the venue identity but still requires scoped order/fill
reads and subsequent account reconciliation. A process death leaves SUBMITTED
for existing startup recovery. Production gate and transport integration remain
unfinished; this change does not enable live trading.

## 2026-10-01 — D073: bounded order I/O must not queue stale sends

Bind the canary HTTP transport to the exact original command and fixed SIG API
POST path. Require a caller-supplied just-before-send authority check; there is
no default authorizer and no live CLI hookup. Count the request conservatively
against the shared process-local budget but refuse immediately if its lock,
capacity or cooldown is unavailable. A budget wait after fresh-account checks
could otherwise delay a send for a minute. Keep one HTTP attempt, no redirects,
exact Decimal-built bytes, fixed errors, and UNKNOWN recovery in the coordinator.
Current official idempotency semantics permit identical-key replay, but this
first transport does not retry automatically or infer account proof from it.

## 2026-10-01 — D074: replay bounded complete batches during REST bootstrap

A busy market previously invalidated every initial REST request on any packet,
even a complete healthy book update. Keep a bounded subscribe-before-snapshot
window and replay it against the authoritative REST book using the pre-request
delivery cursor. Book versions prevent regression. With no initial cursor,
require full pushed books for all exchanges; trade-only batches cannot prove
coverage. Uncertain hints, gaps and overflow retain the stale latch and demand
another REST read. This repairs bootstrap without approving mappings, risk or
trading authority. Preserve existing expiry conservatism and five-minute quiet
refresh cadence.

## 2026-10-01 — D075: recover transient reads without weakening account proof

A network timeout aborts a twelve-read account witness too often on the observed
API. Retry each scoped read at most three times with one/two-second backoff,
retaining identical parameters and all existing consistency/completeness checks.
Do not retry authentication, identity, schema or rate-limit failures; a minute
of 429 cooldown cannot fit inside the account consistency window.

For bounded market observation, replace lifetime disablement after three
transport failures with three-attempt bursts separated by a minute. Keep that
market stale and reserved from decisions until a validated REST/buffer recovery
succeeds. Preserve permanent schema disablement and the global 80/minute budget.
This change supersedes D067 lifetime transient-failure handling where
applicable; it grants no trading authority or freshness from a failed request.

## 2026-10-02 — D076: first canary planning uses real flat-account cash

Reuse the deterministic financial engine at the current planning time, deriving
first-order risk cash from retained account evidence rather than hypothetical
research balances. Restrict this first-trial planner to no positions/orders and
no prior intents; later traded-account planning remains separate work. Bind the
financial proposal to its exact reserved command and require every held fee to
be covered by financial worst-case risk. Loading a research model or producing
a proposal does not promote it or authorize a POST. Production mapping/model/
live-stage controls remain mandatory and unfinished.

## 2026-10-02 — D077: bound pending private subscriptions across sockets

The isolated 100-market diagnostic acknowledged 54 subscriptions before all four
shards hit the ten-second acknowledgement deadline. Bound outstanding joins to
four globally and one per socket instead of queueing every channel immediately.
Allow each join up to 30 seconds within the run deadline, without changing book
freshness, acknowledgement validation, heartbeat or live-authority requirements.
Supabase documents authorization work for private joins:
https://supabase.com/docs/guides/realtime/settings and
https://supabase.com/docs/guides/realtime/protocol. This is a client-side workload
bound, not a claim that venue latency is fixed or acceptance has passed. Preserve
the account consistency window; repeated slow reads never become fresh evidence.

## 2026-10-02 — D078: export fixed protocol fault counters only

Keep an explicit allowlist of safe protocol reason labels in whole-market probe
results. Preserve aggregate failures and market invalidation. Traverse nested
task exceptions without exporting arbitrary messages, response bodies, socket
URLs, close reasons or credentials. Precise failure counters support diagnosis;
they confer no feed health or trading authority.

## 2026-10-02 — D079: one durable cancellation attempt with retained holds

Use a distinct compare-and-swap journal claim before cancellation I/O, preserving
the original order ID and tournament. A mandatory caller gate verifies live-stage
and order scope. Cancellation is risk reducing and may proceed without fresh
account cash, but a receipt never releases funds by itself: scoped order/fill
recovery must establish the terminal state. Do not retry uncertain DELETE results
automatically, including 409/503. The first transport has no live startup wiring.

## 2026-10-02 — D080: startup recovery precedes fresh linked account evidence

At startup, invalidate old open-order lifecycle observations and recover known
orders before rebuilding the account budget. Interrupted sends remain uncertain;
missing identities and unused reservations require resolution rather than resend
or implicit release. Freshness requires a new persisted revision, unchanged
journal and zero-to-five-second capture age. An older successful observation is
never a fallback for failed new reads. Keep the startup command strictly read-only
at the venue and preserve all other production authorization gates.

## 2026-10-02 — D081: bind first-order evidence and recheck finance at send time

Require the execution exchange ID to match the actual normalized quote used by
the proposal. Preserve the applied model/risk inputs in the first-plan envelope;
recheck their decision binding and run the same financial engine at actual send
time. A required quote change or disconnect invalidates that plan, including a
change that reuses an event ID. Do not count a repeated check as a new persistence
snapshot. Require current explicit kill-switch clearance and a separate mandatory
stage/model/mapping authority gate before and after the durable send claim. This
composition supplies financial checks, not production approval or a live CLI.

## 2026-10-02 — D082: release only durable proof that a plan was never sent

Use a distinct abandonment event that can only follow the unchanged RISK_APPROVED
cash reservation. Compare-and-swap under the submission lock makes withdrawal and
send mutually exclusive. Ordinary rejection, timeout, not-found responses and
receipts never establish this proof. Retain original command/key history, release
the never-used notional and fee reserve, and require new linked account evidence
before replanning. The one-attempt coordinator explicitly resolves a pre-claim
failure; every changed or post-claim record remains reserved for recovery. No
automatic network retry or live authority is introduced.

## 2026-10-02 — D083: bounded first-order orchestration defaults to shadow

Refresh linked account proof before each evaluation, bind actual cash and the
approved first-run caps, and require the decision recorder to succeed before
reserving funds. Derive persistence observation identities from source evidence
rather than polling time. Run blocking account and dispatch I/O outside the feed
event loop. Recheck deadline, kill switch, financial evidence and durable account
revision at the transport authorization edge. After a submission claim, monitor
and recover only; do not plan against a traded portfolio. Keep stage/model/mapping
authority and transport construction explicit caller dependencies. This assembly
does not approve a model, connect production feeds, implement automatic cancellation
on halt, or grant live order authority.

## 2026-10-02 — D084: persist and replay exact private financial decisions

Save typed inputs and the complete financial result before reserving funds. Use
canonical JSON with exact Decimal strings, timestamps, tuple/set reconstruction,
strict field sets and a pinned code revision. Recompute the decision during
encoding and replay; reject changed results, unknown schema or a different engine
revision. Decode only types from trusted request annotations; payloads cannot name
imports or callables. The checksum chain detects corruption, not forged approval.

Keep this actual-account journal private and outside public market-data archives.
Use FULL-synchronous WAL commits, bounded records/bytes and verified new-file
backups. A write failure, including uncertain commit acknowledgement, stops before
reservation. Run recording off the feed event loop and retain only the evaluated
market's canonical streams. Startup/replay checks every saved calculation; append
checks the complete checksum chain and its tail without recalculating the whole
history. New code revisions require a new journal; old journals need their pinned
engine for replay. This is decision evidence, not strategy/model/mapping approval.

## 2026-10-02 — D085: account-wide budget and discovery-only bulk quotes

The current official API documentation limits reads per account, across keys.
Conservatively share one process budget without retaining credential material;
reserve account-read headroom and never hold the reservation lock while waiting.
Independent processes are not covered, so production must use one coordinated
worker or an external shared limiter.

Use explicitly tournament-scoped `/exchanges/prices` batches of at most 100 IDs
for cheap whole-market discovery. Require exact catalog identities and complete
responses. Top prices lack depth and an engine capture clock, so they cannot
establish executable freshness or clear feed gaps. Current official changelog
describes best-effort streaming that can drop delayed batches; preserve received
evidence and reconcile current state, without claiming a complete server history.
Production needs periodic reconciliation and fresh candidate depth before sends.
Sources: https://sig.thesuper.market/api/v1/docs and
https://sig.thesuper.market/docs/changelog, checked 2026-10-02.

## 2026-10-02 — D086: reconnect shards and preserve venue-scoped source evidence

Keep subscription revisions local to a connection and reset only a disconnected
shard. A replacement connection resnapshots before publication; token renewal is
shared across shards. Recording callbacks run off the event loop and commit
before applying their inputs. Recording failure terminates the service rather
than continuing decisions with missing audit evidence. Connection boundaries are
internal control records, separate from venue book/control messages.

Store venue market identities directly when the research registry lacks canonical
election metadata; do not invent dates or silently omit those contracts. Preserve
existing canonical-key source records through a versioned schema. Private source
rotation pins code, tournament and registry, and retains interrupted prefixes.
This proves received-input persistence; dropped server batches, canonical replay,
offsite archival and production promotion still require their own evidence.

## 2026-10-02 — D087: one durable whole-competition canonical publisher

Reuse the paired source/canonical archive workflow for full Susquehanna coverage
and explicitly selected references. Publish immutable canonical state only after
the writer commits; queue overload or source recording failure latches a fault
immediately. Source writes run off the event loop, and cancellation drains writes
before capture completion. Preserve venue-only identities for unkeyed contracts
without assigning unverified election dates. Reference selection is provenance,
not mapping approval. Version archived context to pin code, registry, tournament
and reference scope while preserving existing archives.

Source identity must represent an actual engine capture, rather than its local
receipt time. Candidate I/O runs in a worker thread and evaluation timestamps are
read after it completes. These changes preserve financial freshness and signal
persistence rather than bypassing the decision gates. This capture path supplies
state and fault callbacks; it does not itself authorize or submit orders.

## 2026-10-02 — D088: validate a shared Kalshi cursor before routing depth

Use documented `market_tickers` subscriptions with at most 50 markets per shard.
Treat SID/sequence as subscription-wide, then route independently validated books.
The actual two-market diagnostic observed one SID and consecutive snapshots;
live delta behavior still needs acceptance. A mismatch conservatively invalidates
the entire shard and reconnects rather than guessing cursor semantics. Preserve
source cursors in raw evidence; canonical replacement quotes carry no invented
per-market sequence. Selected references remain explicit, and no reference orders
or private Polymarket functionality are introduced.

## 2026-10-04 — D089: batch durable capture writes and isolate archive verification

Resolve observed writer overload by reducing durable transactions and moving
immutable segment verification to a separate bounded worker. Preserve original
record order, event identities and hash chains. Do not enlarge the canonical queue,
discard venue inputs or substitute receipt clocks. Archive backlog is a fixed
fail-closed error. This throughput change does not grant model, mapping or live
execution authority; connected acceptance must be rerun on the exact release.

Follow-up evidence requires capacity proportional to the validated catalog:
four pending events per watched market plus reference scope, capped at 1024.
This accommodates disconnect/reconnect bursts while retaining bounded memory,
durable source evidence, stale-quote rejection and hard overload failure.

## 2026-10-04 — D090: recording faults revoke a connected session permanently

Use one immutable published feed state and a permanent fault latch shared by
capture and the first-order controller. Any recording failure or operator kill
fault blocks the final send gates even if a late callback publishes another book.
Supervise feed and controller lifetimes together and drain already-started account,
audit and send work on cancellation. Preserve durable claims for reconciliation;
do not automatically resend or infer that cancelling an asyncio waiter cancelled
its blocking operation. This connection grants no model or live authority.

## 2026-10-04 — D091: verify wheel content before trusting release revision labels

A manifest that hashes a wheel does not prove the wheel matches its claimed source
revision. Rebuild explicitly, reject source/wheel inequality in wheel_smoke, and
compare packaged source with pinned Git bytes before release packaging. Mark the
mislabelled 5ed3c0b acceptance evidence invalid for that revision; preserve its
private data and the original service. No live authority crossed this defect.

## 2026-10-04 — D092: reserve workers for durable capture progress

A bounded async queue alone cannot guarantee progress when its writer shares a
thread pool with slow network operations. Use one dedicated canonical-write worker
and one dedicated immutable archive worker; keep network concurrency/read budgets,
queue bounds, durable-before-publication and fault latching unchanged. Regression
requires publication and archival while the default network executor is occupied.

## 2026-10-05 — D093: record stale transitions once while retaining every raw hint

The 180-second worker timing run retained 7,257 raw records, but repeated stale
hints produced 6,653 invalidation calls occupying 111.292 seconds, versus 187
quotes occupying 3.226 seconds. Canonical disconnects describe transitions from
a usable observation to an invalidated one. Coalesce repeated invalidation hints
per market and venue until another quote is queued; source callbacks still commit
every raw message first. Never coalesce quotes, distinct venue/market faults, or
a new disconnect following recovery. Preserve the hard bounded-queue fault.

Batch rotation seed quote/evaluation pairs in bounded transactions, retaining
original source and receipt clocks, deterministic order and checksum format.
Switch the writer target only after all seed commits succeed; retain the previous
target if seeding fails. The changed capture sequence is pinned by code revision;
previous archives retain their existing immutable replay path. This is a data-plane
throughput change, not mapping, model or submission authorization.

## 2026-10-05 — D094: refresh quiet references with actual snapshot clocks

Use documented get_snapshot requests on the existing Kalshi subscription rather
than granting freshness from receipt time or silently loosening the age gate.
Actual two-market testing verified consecutive shared cursors and fresh server
sending times; each response also carries its request id. Permit that bounded
integer field in snapshot parsing/capture, match it to the pending request, and
retain the original source frame before publication. Missing/partial/late replies
and cursor/identity faults revoke the shard until reconnect. Keep a single pending
request, bounded refresh timing and strict source schema. No generic control frames
or private reference-venue trading scope are added. This does not approve mappings
or a production valuation model.

## 2026-10-05 — D095: separate transport acknowledgements from durable processing

The 600-second 5e6ba68 capture completed without writer overflow but recorded
four unacknowledged heartbeat faults. The receive coroutine previously awaited
each source write before reading protocol replies. Keep one socket reader and
move ordered durable processing to a separate task with a 256-frame queue and
a 1 MiB raw-byte bound per shard, including the in-flight frame in byte accounting.
Keep actual receipt clocks captured at socket receipt; source commits still precede
book processing and publication. REST bootstrap waits for a finite received
watermark to be processed before publishing or replaying its snapshot.

Overflow invalidates the shard and retains accepted frames plus the overflow
frame in arrival order. Cancellation drains in-flight source writes and queued
raw evidence before recording disconnects, without publishing more books.
Unprocessed accepted frames prevent a healthy end-of-run claim. Storage failure
still halts the entire capture. No endpoints, financial authority, source-clock
semantics, market scope, or risk limits change. Local regressions cover blocked
source writes, heartbeat ACKs, bootstrap ordering, cancellation and both buffer
bounds. Full local gate and actual-worker acceptance are required before release.

## 2026-10-05 — D096: explicit whole-competition reference scope

The connected writer already groups Kalshi subscriptions in batches of at most
50 and maintains per-market Polymarket streams, but its capture entry point used
the pilot loader ceiling of four. Permit an explicit bounded selection of up to
224 only for whole-competition capture, leaving the pilot default at four.
Do not infer mapping authority from monitoring scope, weaken identity validation,
or silently invent canonical dates for the four control entries. The 220 eligible
reference identities load together and retain exact provenance; complete 224
reference integration and actual-worker acceptance remain required. Report
permanent disabled market IDs separately so runtime validation faults can be
repaired from precise evidence rather than guessed from aggregate counters.

## 2026-10-05 — D097: drain normal accepted prefixes before disconnect

The b0300ea worker run has no heartbeat faults but every shard ends with accepted
raw frames not applied because the observation timer cancels the processor.
Distinguish normal observation completion from failure/cancellation: stop all
producers, wait for the finite received watermark to be processed inside the
open socket context, then stop the processor. Limit that processing allowance
to 30 seconds beyond the observation duration. Exceeding the allowance follows
the existing raw-retention/failure path; do not convert dropped application work
into a successful readiness claim. This fixes completion semantics, not the
remaining market initialization/reference/production-execution gates.

## 2026-10-05 — D098: respect documented optional Kalshi subtitle metadata

Fresh official control-market responses omit subtitle; the current official
OpenAPI Market schema lists it as an optional string. Treat an absent subtitle
as empty display metadata, while rejecting a present non-string value. Keep
ticker, event relation, title, side labels, active status, source update time
and rules mandatory for our mapping validation. Do not infer freshness or
contract identity from the optional display field. Official schema retrieved
from https://docs.kalshi.com/openapi.yaml on 2026-10-05.

## 2026-10-05 — D099: commit mixed canonical transitions in bounded FIFO batches

The 220-reference timing run consumed only 1,388 of 2,412 arrivals before the
1,024-slot queue filled; 1,369 separate canonical transactions cost 13.305
seconds. Group up to 128 already-queued quote/gap transitions into one atomic
commit. Preserve each quote's evaluation, every material gap, FIFO order, source
and receipt clocks, individual event IDs and per-event checksum chaining.
Periodic evaluation and stop markers are barriers. Keep the existing overflow
fault and queue bound. Publish canonical and rotation state only after commit,
so transaction failure cannot expose a partial batch as current truth. This is
a throughput repair, not approval to trade or proof of full-scale acceptance.

## 2026-10-05 — D100: launch the existing reference strategy before refinements

The user explicitly restated that getting a functioning bot live takes priority
over research expansion and architectural refinements. Wire the existing feeds,
account proof, deterministic reference valuation, risk, durable intent and fixed
order transport into one run command. Initial bounded operation may use a fresh,
validated subset; unused market initialization and full-reference throughput are
not prerequisites for that first stage. The specified 224-mapping production
scope remains the eventual target. Do not relax per-trade freshness, account
recovery, agreed spending caps, or order uncertainty handling.

The fixed baseline uses equal Kalshi/Polymarket reliability, a 5-second freshness
limit, a 0.01 mapping penalty, a 0.02 minimum conservative edge, and a 0.10-per-share
cost buffer. This buffer is a conservative first-stage allowance, not a claim
about venue fees or an independently fitted political model. First execution is
one whole share and one attempt, followed by monitoring and scoped cleanup;
normal repeated trading is not claimed by that bounded controller.

## 2026-10-05 — D101: retain fractional executions without changing order sizing

Official fills can be fractional even when requested quantities are whole shares.
Preserve fractional fills as exact bounded Decimal values in lifecycle recovery
and private journals. Keep whole-share order requests and existing integer
journal encodings unchanged. Fractional journal values use fixed decimal strings;
never round executed quantities or discard their fill identities.


## 2026-10-05 — D102: bootstrap selected execution markets before unrelated books

The connected AWS shadow runner obtained reference quotes and nine account
checks but no selected execution books in its three-minute window. Preserve
explicit deterministic catalog order when forming feed shards and place the
selected trading markets first. Keep every catalog market and subscription;
change startup scheduling rather than requiring whole-catalog initialization
before the first trading decision. No source clock or freshness limit changes.


## 2026-10-05 — D103: keep the first-order operating feed scoped to its selected markets

The prioritized whole-catalog trial did record healthy selected books, but only
one snapshot per selected market and no usable decision across nine account
checks. Whole-catalog bootstrap/repair competes with execution-book recovery.
The bounded first-order runner now subscribes only to its explicitly selected
execution and reference markets. Its catalog and mappings still receive fresh
validation, and every required decision input is recorded. The existing complete
catalog collector is retained and restored after bounded acceptance sessions;
full-catalog operation remains a separate later expansion. This change does not
relax synchronization or turn stale books into fresh observations.


## 2026-10-05 — D104: refresh quiet public reference books for the first trading path

The executed two-contract trial rejected all 18 decisions: Polymarket source
quotes exceeded five seconds in 12 samples while every Kalshi sample remained
fresh. A four-contract shadow trial similarly rejected nine decisions. A fresh
public REST book carried an 899-ms-old source timestamp, proving an authoritative
refresh can supply current information without rewriting venue time.

Enable a two-second public Polymarket snapshot refresh only in the selected
production feed. Reuse existing public book parsing, identity/version checks,
source-before-canonical persistence, recovery timeout, and buffered-frame barrier.
Preserve the socket and original source timestamps. Default collectors retain
their existing scheduling. Do not change financial thresholds, execution scope,
account read limits, or first-stage caps. Official public book documentation
was rechecked at https://docs.polymarket.com/market-data/prices-order-books.md.


## 2026-10-05 — D105: discard the snapshot experiment after no measured benefit

The connected six-contract trial on 4cb3a23 passed operating and replay checks
but all seven decisions still rejected stale inputs. REST snapshots also carried
old source timestamps. Read-only replay of 34 saved decisions at reference age
limits of 5, 30, 60, 120 and 300 seconds produced no qualifying trade at any limit
while keeping execution freshness at five seconds. Do not retain extra public
polling or relax financial/data thresholds to manufacture an order. Restore the
source validated in production ececbfe and close PR #53. The bounded first stage
can wait for a qualifying opportunity using its existing authority and limits.


## 2026-10-05 — D106: operate the accepted first stage while waiting for a signal

Run the already accepted ececbfe entry point on the existing worker through a
transient bounded operating unit. Up to six ten-minute sessions share the same
private account/intent journal; stop after any intent or a nonzero runner exit.
The existing controller blocks further attempts after a durable claim, receipt,
unknown result or filled position, so the total first-stage allowance remains
one one-share attempt. Revalidate rules/account state on each session startup.
Keep all financial, freshness, spending and scope gates. HALT stops new exposure
and the Python runner performs its existing scoped recovery/cancellation. Restore
the full collector on normal unit exit. No new AWS resource, public service or
portfolio-wide repeated trading is authorized or claimed by this operating unit.


## 2026-10-06 — D107: connect actual holdings to the existing trading controller

Use the existing financial engine, risk gates, durable admission and order
transport for repeated one-share BUY limits. Bind verified account holdings
instead of replacing them with an empty portfolio. Replan only after terminal
orders and a fresh linked purchase proof; unknown orders remain blocked and
known open orders are cancelled before the next account observation. Preserve
the current notional, cash, gross and outstanding-order limits. The default
first-stage runner remains limited to one attempt; the new explicit repeated
mode is shadow by default and does not itself grant live authority.

For the initial validated House D/R scope, include D, R and neither-party
outcomes per race. Enumerate the candidate race while retaining the minimum
payout across each other race; exhaustive joint-enumeration tests verify this
exact loss bound. No probabilistic political model or independence assumption
is added. Mark held YES at bid and NO at complementary ask, only to executable
visible depth; mark unavailable depth at zero. Missing/stale held books reject.

Within the linked BUY-only ledger (no sales, netting, fees or settlements), cash
plus full held payouts bounds historical equity peaks conservatively. Retain
that bound after restart rather than assuming no previous drawdown. Keep exact
fractional holdings in private financial replay and allow 24 decimal places in
risk amounts to retain six-place canonical prices times 18-place fills. Monetary
caps do not increase. Source gates also bind every held execution quote and
reject age expiry at the HTTP edge.

Official trading and tournament guides rechecked on October 6:
https://sig.thesuper.market/docs/markets-and-trading and
https://sig.thesuper.market/docs/tournaments-and-organizations.
Live order/fill acceptance and normal repeated-stage operating acceptance are
not claimed by the local implementation.


## 2026-10-06 — D108: supervise the existing controller rather than add a scheduler

Use one hardened systemd unit for position-aware shadow operation. Its normal
ten-minute exit starts another freshly validated session against the same
private account journal. Conflicts prevent concurrent capture/first-canary
processes from consuming the shared credential budget. The HALT condition blocks
restarts; keep the original capture release available for rollback. Pin the
CI-tested 95d2671 artifact and retain shadow operation until the actual canary
lifecycle is accepted. This adds no AWS resource or public network service.

## D109 — Private local monitoring and explicit emergency stop (2026-10-06)

User requested an order/activity dashboard and then specifically requested the
existing kill switch on it. Use one loopback-only standard-library HTTP listener
on the Mac and existing AWS SSM access, without new cloud infrastructure or venue
requests. Remote snapshots query SQLite read-only, reuse the existing verified
intent fold, replay sampled decisions, and export only selected normalized fields.
The trading release and authority are unchanged. Show stale/unavailable evidence
rather than implying a current connection or reconciliation result.

The dashboard has one write action: authenticated, same-origin POST /halt sets
both existing persistent HALT files and stops both trading controllers. It never
resumes trading, changes risk, submits orders, or liquidates positions. Require
exact loopback Host/Origin plus a per-process secret token; confirmation requires
fresh observations of both markers and stopped units, not mere SSM acceptance.
Retain unknown orders in the display even ahead of the account snapshot. Browser
kill testing intercepts the request so review does not stop the active canary.
Sharing the localhost URL does not grant remote access; authenticated remote
sharing is outside this change.

## D110 — Hosted HTTPS dashboard with owner/viewer roles (2026-10-06)

User explicitly requested an accessible website and delegated the domain choice.
Prepare susqali.3.145.14.189.nip.io on the existing EC2 worker, with Caddy HTTPS,
independent owner/viewer logins, loopback backend, and a fixed privileged halt helper.
No new paid resources or domain purchase are needed. AWS usage charges remain
possible; publication waits for cost approval per the user's standing instruction.
The website request authorizes its intended authenticated network scope but does
not waive that cost instruction. Do not publish account views anonymously.

Keep the trading process/release untouched. Hosted snapshots read journals locally,
while Caddy overwrites authenticated role headers. Both proxy and app deny viewer
stop requests; original HTTPS Origin, method and per-process token are enforced.
Bound web CPU/memory/tasks. The free address depends on the existing public IP;
change it if that IP changes. A custom domain remains an optional later refinement.


## D111 — Approved hosted dashboard publication (2026-10-06)

The user approved the concrete existing-worker deployment and possible AWS usage
costs. Publish the authenticated HTTPS website described in D110. No domain or
additional server was purchased. Owner controls the existing kill switch; viewer
access is read-only. This authorization does not change live trading authority or
financial limits. Preserve private credentials outside version control and retain
the pinned trading release while deploying the dashboard separately.


## D112 — Replace first-stage signal placeholders within existing caps (2026-10-06)

User authorized completion of the launch checks and continuous trading within
existing limits. The current 95d2671 canary has 150 recorded decisions, no intents:
123 stale/missing, 26 uncertainty failures, one maker/taker wait. Read-only scan
of all 92 directly mapped House contracts found headline discrepancies up to
0.0925, insufficient for the placeholder 0.10 cost buffer before uncertainty.
These discovery prices do not prove depth, freshness, rules or an executable edge.
Use a provisional 0.01 per-share execution allowance and matching fee hold, and
0.02 age-uncertainty scale, retaining full-spread/disagreement penalties, 0.01
mapping floor, strict five-second source/receipt freshness and 0.02 minimum net
edge. This replaces uncalibrated first-stage placeholders; it is not an empirical
fee/slippage model or proof of profitability. Validate in shadow, then a one-share
canary before repeated operation. Preserve all agreed notional/cash/gross caps.
No future larger sizing or new venue authority is implied.

## D113 — Normalize REST NO fills separately from realtime (2026-10-06)

Fresh official API documentation explicitly describes REST Fill.price and
/orders/{id}/fills prices/averages as side-relative, while realtime prices are
YES-denominated. Earlier recovery assumed REST prices were already on the YES
basis. Normalize NO portfolio fill prices at the account parser and NO order fill
prices/average at the live witness reader. Internal ledgers and durable witnesses
retain their existing YES basis; do not complement stored witnesses on replay.
New regression covers NO purchase cash/cost basis, known-order recovery/restart
and both YES/NO reader semantics. Official source refreshed:
https://sig.thesuper.market/api/v1/docs.


## 2026-10-06 — D114: preserve safe execution failure diagnostics

The first live claim on dfd9c90 became UNKNOWN without a placement receipt.
The coordinator hid every post-claim exception and the fixed transport discarded
all HTTP errors, preventing diagnosis of preflight refusal versus venue error
versus receipt schema failure. Add fixed phase diagnostics and only allowlisted
constant error codes/reasons. Keep raw bodies, callback exception text and
credentials private. These diagnostics grant no retry, no rejection inference,
no abandonment of claimed unknown orders and no extra submission allowance.

Read-only complete histories after the attempt were empty. An identical original
key/payload replay after expiry returned expiration validation, not an original
receipt. Preserve the journal and hold; do not reset to a flat journal to launch
continuous trading. Resolve this identity/outcome before any fresh submission.


## D115 — Withdraw only provably unsent dispatch claims (2026-10-07)

Review confirmed a local classification bug: final gate/preflight failures before
HTTP opens were recorded as UNKNOWN, indistinguishable from a lost receipt.
A running dispatcher may now durably withdraw its exact SUBMITTED claim using
revision CAS only when its own pre-send gate fails or the trusted fixed transport
explicitly certifies that no HTTP request was opened. Keep the original claim
in the journal. Never apply this to UNKNOWN, restart recovery, network errors,
HTTP responses, or receipt failures; concurrent state changes refuse withdrawal.
Require fresh account state before another plan; never resend this intent.

The historical original UNKNOWN cannot be reclassified with this new program-flow
evidence. Its receipt was lost and its hold remains. Read-only account identity
was checked against the user-confirmed website username; the accounts match.
The website screenshots and complete API histories agree: opening deposit only,
no open orders or holdings. This does not establish the original request outcome.
Support contact was explicitly authorized but was not sent because browser
control was denied. No claim of venue rejection or successful live trading.


## D116 — Operator-directed move past the original unknown request (2026-10-07)

User explicitly instructed: "no dont send an email, just forget about that order,
and move on" after the unknown-order blocker and missing receipt were explained.
Cancel the authorized support contact. Treat this as a specific operator override
of D114's requirement to recover the original identity before any fresh attempt.
It is not proof of rejection, non-transmission, cancellation or reconciliation.
Preserve the original UNKNOWN journal and evidence in a private archive; never
rewrite it as proven unsent. Start a fresh operational journal only after checking
the same account, complete empty order/fill histories, deposit-only transactions,
empty positions and unchanged balance. Fresh production bootstrap still validates
account history, mappings, data freshness, limits and kill switch before sending.

The original one-share limit request expired hours earlier. Its historical
outcome remains uncertain and is accepted as such by this operator instruction.
Authorize one further one-share canary using verified release 7ed2f67; no
automatic second attempt after a new uncertain outcome. Existing dashboard stop
and continuous-trading-off state remain. Reassess before enabling continuous
operation; this exception must not become automatic unknown-order recovery.


## D117 — Accept plain cash economics in placement receipts (2026-10-07)

The operator-authorized replacement canary filled one NO share on exchange 899
at 0.785. Dispatcher diagnostics localized the failure to receipt ingestion.
Exact-key, exact-payload recovery returned the stored 200 receipt with venue ID
18504332, traded quantity one and open=false. The parser rejected non-null ALL
execution metadata, even though this was a plain cash purchase with no collateral
savings, advances, repayment, relationships, guaranteed floor or redemption.

Accept this precise zero-relationship shape only when full notional cost,
effective entry cost and net buying power impact equal the receipt's total cost.
Keep nonzero relationship/collateral/redemption effects unsupported. Refresh the
official API schema; its AllExecutionEconomics defines these fields, while the
observed additional redemptionCredit field is allowed only as zero. Validate
field sets and exact decimal amounts. Preserve original request binding and
require subsequent authoritative order/fill and complete account reconciliation.
Do not infer the archived first attempt's outcome from this new successful order.

The recovered order-detail read also exposed a documented Order schema extension:
quantityFilled and terminalReasonCode. Accept the legacy durable-witness shape
or the current shape with both fields. Validate nonnegative closed fill quantity
bounded by reported order size, bounded reason text, and null terminal metadata
for open orders. Normalize to the existing core order DTO; neither redundant
field replaces complete fill history or supplies an inferred terminal outcome.

The next binding check identified only expiry precision: the engine truncated
the original timestamp by 93 microseconds to milliseconds. Accept exact original
expiry or its exact millisecond floor (never a general tolerance or a later
expiry). Preserve the original command/idempotent payload on replay. New
production candidates use millisecond expiry initially. Regression verifies exact
truncation succeeds while one-millisecond shifts in either direction stay UNKNOWN.

Complete account proof exposed one more legacy restriction: a BUY trade's
settlementOption is the exchange outcome label (actual response YES for our
NO-side fill), not evidence of a settlement transaction. Permit known YES/NO
labels on trade entries only, without using them to infer fill side, cash or
position. Retain signed authoritative fill quantities, exact notional matching,
all economic-kind restrictions and unknown-label rejection. Deposit labels
remain forbidden. Tests cover both labels on both fill sides and unknown labels.


## D118 — Reconcile rounded portfolio display against an exact ledger (2026-10-07)

The filled share has exact notional 0.785, but portfolio costBasis/summary report
0.79 and tournament myBalance reports 99999.22. Official TournamentSummary
documents myBalance rounded to two decimals. Complete fills and economic history
prove exact cash 99999.215 and cost basis 0.785; FIFO lot and avgCost also show
0.785. Do not weaken exact internal arithmetic or treat rounded display as an
exact cash ledger. Match each display amount either exactly or to its explicit
two-decimal HALF_UP representation, rejecting any other value. Portfolio summary
may equal the sum of individually verified display cost bases. Normalize the
observed account to independently reconstructed exact cash/cost only after all
contract/side/quantity, completeness, stability, journal and display checks pass.
Retain normal lifecycle proof requirements; unlinked ledger proof grants no
submission authority. Regression uses the actual half-cent NO purchase shape
and rejects one-cent cash, basis and summary mismatches.


## D119 — Recover lost cancellation acknowledgement from explicit terminal evidence (2026-10-07)

Continuous one-share execution submitted order 18593020. Its cancellation path
raised uncertainty, while stable authenticated order detail proves open=false,
terminalReasonCode=UserRequested, quantityFilled=0 and complete fills are empty.
The old normalized order DTO discarded this engine metadata and therefore could
not recover without a DELETE receipt. Preserve non-null terminal reasons and
reported terminal fill quantity in scoped durable witnesses. Resolve cancellation
only for UserRequested or SelfTradePrevented, on a closed original-bound order
with complete stable fills exactly matching quantityFilled. Unknown/null reasons
and conflicting terminal fill counts remain unresolved. Existing cancellation
receipts, expiry witnesses, full-fill priority and account proof remain required
where applicable. Legacy durable witnesses retain their original representation.
No order creation retry or automatic replacement of unidentified UNKNOWN orders.


## D120 — Accept documented unused lending-capacity envelope without spending it (2026-10-16)

Fresh startup failed because the collateral endpoint now returns data plus
availableAdvance (actual scoped response: empty components and zero capacity).
Refreshed official /api/v1/docs confirms a required nonnegative availableAdvance
total alongside unchanged collateral rows. Accept the legacy and current envelope,
validate the new decimal, and retain only outstanding component advances for
the existing linked cash-only ledger. Available lending capacity grants no cash,
extra buying power, netting or execution authority. Invalid capacity and unknown
fields remain fail-closed. This is an API contract update, not a risk-limit change.


## D121 — Accept the venue's authenticated realtime hostname (2026-10-16)

Post-deploy startup failed closed before new order activity. Bounded shadow
diagnosis identifies invalid_realtime_session; the authenticated token endpoint
returns the unchanged five-field session envelope but supabaseUrl now points to
https://realtime.thesuper.market. Fresh official /api/v1/docs explicitly says
the realtime server may not be a *.supabase.co address and must be read from
the minted session. Allow this exact venue-controlled hostname in addition to
the existing Supabase project host pattern, retaining HTTPS, no credentials,
no explicit port, root path only, no query/fragment and normal token handling.
Do not accept arbitrary destinations or hostname suffix lookalikes. Regression
checks the current host and rejects insecure/confusable variants.


## D122 — Owner pauses trading until full buy/sell functionality (2026-10-16)

User: "pause and dont start again until the bot has full buy and sell
functionality". This suspends all prior continuous buy-only launch authority.
Invoke the existing root-owned halt helper; verify both persistent HALT files
and stopped trading controller. Leave dashboard/web services online. Do not
clear either marker, restart the buy-only runner, create new live orders, or
liquidate existing positions during implementation. The prerequisite is complete
buy/sell lifecycle handling, share reservations/no overselling, exact sale cash
and cost-basis reconciliation, deterministic exit rules and meaningful round-trip
verification. A successful purchase/fill alone is not full position management.
Do not treat the earlier dashboard review as approval to bypass this restriction.
# D123 — Fully backed cash sales and reference-value exits (2026-10-16)

Implement the owner's requested complete buy/sell path while preserving D122's
pause. Reuse the existing decision, admission, receipt and recovery machinery.
Do not add an independent liquidation service or bypass risk controls.

The current official [API contract](https://sig.thesuper.market/api/v1/docs)
documents that flat, wrong-side or oversized SELL commands can become a
complementary BUY. Require owned shares minus retained sale holds, reject
canonicalized receipts, and reconcile the original explicit action. SELL uses
the executable bid and must exceed reference hold value after existing costs,
uncertainty and edge threshold. Entry price alone is not an exit signal.

Reconstruct full cash-trade history with FIFO lots, exact proceeds, realized
profit/loss, opening balance and conservative historic equity peak. No shorting,
lending, settlement or implicit opposite-BUY netting. Preserve original BUY-only
durable records and schema-1 decision replay. Policy now allows backed sales;
that policy grants no live authority and does not remove the persistent HALTs.

Keep the existing hard caps. Whole-share API precision leaves sub-share residuals
unsellable through this endpoint. Local fake-venue round trips and read-only
connected proof do not establish actual venue SELL acceptance. A bounded live
sale requires the owner's explicit stage approval after the completed review.
