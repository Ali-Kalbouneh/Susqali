# Predictions Cup Trading Bot — Project Specification and Agent Operating Guide

**Document status:** Authoritative implementation brief  
**Version:** 1.2  
**Prepared:** September 28, 2026  
**Last updated:** September 29, 2026  
**Competition:** Susquehanna 2026 Midterm Elections Predictions Cup  
**Trading window:** October 1, 2026 at 12:00 p.m. ET through November 4, 2026 at 12:00 p.m. ET

---

## 0. How Codex must use this document

This document is the project charter, technical specification, financial-logic specification, testing policy, and execution guide for the project. Treat it as the primary statement of the user's intent.

When implementing this project, Codex must:

1. Preserve the stated objective, financial philosophy, market scope, and safety constraints.
2. Work in small, testable modules rather than producing a single large trading script.
3. Classify meaningful milestones as either **MICRO checkpoints** or **MACRO checkpoints** using the protocol in this document.
4. Test at every checkpoint. Testing is part of implementation, not work deferred until the end.
5. Prompt the user for personal code review at every MACRO checkpoint.
6. Treat a missing response to a MACRO review request as **pending review, not approval**.
7. Continue useful work on independent modules while a MACRO review is pending. Do not stop the entire project merely because the user has not responded.
8. Never cross a safety-critical pending gate—especially live order submission—without the required tests and explicit user authorization. Instead, continue with tests, documentation, replay tooling, analytics, adapters, or another independent workstream.
9. Keep a machine-readable implementation status file and a human-readable checkpoint log so work can resume after context loss or a restart.
10. Verify current API documentation and competition rules before relying on any endpoint, schema, authentication method, rate limit, or order behavior.
11. Do not perform live trades, create paid cloud resources, expose network services, or use credentials until the user has authorized those actions.
12. Preserve reproducibility: a recorded input stream plus a versioned configuration must recreate the same decisions.
13. Continuously search for additional repeatable ways to earn SUSQies—including arbitrage, relative value, market making, execution advantages, and portfolio efficiencies—rather than limiting the project to three-venue price comparisons. New ideas must enter the research and promotion pipeline before receiving live authority.

If this document conflicts with a later explicit user instruction, the later instruction controls. Record the change in the project decision log.

---

## 1. Mission and objective

### 1.1 Primary mission

Build and operate an automated trading system for the Susquehanna 2026 Midterm Elections Predictions Cup. The first strategy will use Kalshi and Polymarket as the primary external probability references and trade Susquehanna competition markets when the executable Susquehanna price differs sufficiently from the external consensus.

That reference-value strategy is an anchor, not the bot's entire mandate. The system must also search Susquehanna's market structure, order books, related contracts, fills, and accumulated data for other positive-expectation activities. These may include genuine arbitrage, complete-set inconsistencies, relative-value trades, stale quotes, market making, lead-lag effects, temporary liquidity imbalances, execution improvements, and capital-efficiency opportunities.

The baseline strategy is based on the belief that Kalshi and Polymarket generally have enough participation and real-money price discovery to provide credible information. Smaller bookmakers and low-volume prediction venues are deliberately excluded from the core reference calculation. New profit hypotheses may use internal Susquehanna data and relationships without requiring an external benchmark, provided they are explainable, testable, and approved through the promotion process.

### 1.2 Tournament objective

The practical objective is to finish with the highest possible final Susquehanna competition balance and maximize the probability of the best achievable leaderboard rank.

This is a finite-horizon, rank-based contest—not an indefinite investment portfolio. The bot should therefore distinguish between:

- maximizing expected final SUSQies;
- maximizing the probability of finishing first;
- maximizing expected prize value; and
- avoiding premature ruin that would eliminate the ability to exploit later opportunities.

The official prize-weighted objective can be expressed as:

\[
U = 30{,}000\Pr(R=1) + 5{,}000\Pr(R=2) + 2{,}500\Pr(R=3)
\]

where \(R\) is final leaderboard rank. Early in the competition, expected balance growth and survival should dominate. As the deadline approaches, the bot may increase or decrease variance according to leaderboard position.

### 1.3 Terminal wealth

Trading ends on November 4, but final rankings are confirmed after all markets settle. The relevant terminal quantity is therefore final settled wealth, not merely uncommitted cash at the trading cutoff:

\[
W_{final} = C_T + \sum_i q_i \mathbf{1}\{i\text{ pays }1\}
\]

where:

- \(C_T\) is available competition currency after trading closes;
- \(q_i\) is the number of shares held in outcome \(i\); and
- a winning share pays 1 SUSQie while a losing share pays 0.

### 1.4 Success criteria

The project succeeds technically when:

- live data from all required venues is normalized reliably;
- the same decision can be reproduced from recorded inputs;
- every order passes explicit risk controls;
- order state and account state recover correctly after disconnects and restarts;
- the bot can operate unattended on AWS EC2;
- the system continuously records enough data to evaluate and improve itself;
- shadow and canary testing demonstrate correct behavior before normal live sizing; and
- the user receives clear review points at major milestones.

The project succeeds strategically when it compounds genuine discrepancies and other validated sources of positive expected value without allowing operational errors, correlated overexposure, uncontrolled experimentation, or unbounded sizing to destroy the bankroll.

---

## 2. Authoritative competition context

As of this document's preparation:

- Participants begin with **100,000 SUSQies**.
- At least one trade is required to receive a rank.
- Trading opens October 1, 2026 at noon ET.
- Trading closes November 4, 2026 at noon ET.
- Final standings are confirmed after all markets settle.
- Rankings are determined by final SUSQie balance.
- Prizes are $30,000 for first, $5,000 for second, and $2,500 for third, subject to the official rules.
- Susquehanna allows automated strategies through participant API keys.
- Markets are peer-to-peer; execution requires a compatible counterparty or market-maker quote.
- YES and NO are complementary. A winning share pays 1 SUSQie.
- Selling a side is economically implemented through the opposite complementary side according to the platform's documented mechanics.

These facts must be rechecked against current official rules before live deployment. The code should not hard-code dates or prize amounts where configuration is more appropriate.

---

## 3. Scope and non-goals

### 3.1 In scope

- Susquehanna market discovery, account state, positions, orders, fills, and trading.
- Kalshi market data through documented public or authenticated data channels.
- Polymarket market data through documented public data channels.
- Deterministic market mapping between the three venues.
- Fair-value estimation from Kalshi and Polymarket.
- Discrepancy, relative-value, and arbitrage-like opportunity detection.
- Continuous discovery and evaluation of additional profit-generating strategies using Susquehanna market structure, microstructure, related contracts, execution data, and portfolio state.
- Mathematically supported position sizing and portfolio risk control.
- Limit-order and marketable-order execution logic.
- Continuous collection of market, decision, order, and outcome data.
- Post-trade evaluation, calibration, lead-lag analysis, and correlation research.
- Replay, simulation, shadow mode, canary mode, and live mode.
- AWS EC2 deployment and operational monitoring.
- Leaderboard-aware changes in risk appetite near the end of the competition.

### 3.2 Initially out of scope

- Using smaller bookmakers as core fair-value sources.
- Placing real-money orders on Kalshi or Polymarket. They are reference venues unless the user later expands scope explicitly.
- Building an independent political forecasting model before the reference-market system works.
- High-frequency latency competition requiring colocated infrastructure.
- Kubernetes, distributed microservices, or unnecessary infrastructure complexity.
- Fully autonomous promotion of newly learned models into live trading.
- Automatically granting live authority to a newly discovered profit hypothesis merely because it performed well in-sample.
- Treating candidate baskets or combination contracts as exact substitutes without an explicit transformation model.
- Scraping data when a documented API provides the same information.

---

## 4. Core engineering philosophies

### 4.1 Deterministic core, replaceable edges

The financial decision engine must be a pure or near-pure function. Network access, database writes, and order placement belong outside it.

Conceptually:

```text
Decision = Strategy(
    NormalizedMarketState,
    PortfolioState,
    MappingRegistry,
    RiskParameters,
    CompetitionState
)
```

The same inputs and code version must produce the same decision.

### 4.2 Modular monolith

Use one deployable application with strongly separated internal modules. This is preferable to microservices for a one-month competition with a modest number of markets. Internal queues and interfaces should preserve boundaries without creating distributed-system overhead.

### 4.3 Event sourcing and replayability

Record every material external input and internal decision as an append-only event. Persist the original venue message and the normalized representation. Historical replay must drive the same strategy and risk code used in live mode.

### 4.4 Fail closed

If data is missing, stale, contradictory, or unreconciled, stop opening new exposure. Position-reducing actions may remain available when safe.

### 4.5 One authoritative writer

Exactly one component should mutate canonical order, position, balance, and reservation state. Feed handlers and strategy tasks publish events; they do not independently mutate portfolio truth.

### 4.6 Explicit modes

The system must have clearly separated operating modes:

```text
BACKTEST  -> historical data only
REPLAY    -> recorded live event stream
SHADOW    -> current live data, no order submission
CANARY    -> live orders under very small limits
LIVE      -> approved production limits
HALTED    -> no new risk; reconciliation and safe cancellations only
```

Live behavior must not be enabled merely by running the program. It must require explicit configuration and authorization.

### 4.7 Learning does not equal authority

The system may learn continuously, but learned parameters should first run as a challenger in shadow mode. A production champion remains fixed until a challenger passes testing and promotion review.

### 4.8 Simplicity over cleverness

Prefer transparent formulas, explicit state machines, and conservative recovery behavior. A simple strategy that can be replayed and trusted is more valuable than a complicated strategy whose decisions cannot be explained.

---

## 5. Market-mapping policy

### 5.1 Research result

The current Susquehanna catalog contains:

- **237 party-specific contracts**;
- **117 underlying races or chamber-control questions**;
- **224 contracts with direct party-level counterparts on both Kalshi and Polymarket**;
- **107 races fully eligible after a live mapping/rules checksum**;
- **2 chamber-control races that are direct and usable but contain uncommon definitional edge cases**;
- **3 mixed-status races where Democratic and Republican legs are direct but the Independent leg is not equivalent**; and
- **5 races with at least one venue offering only candidate-specific or combination products instead of a direct party contract**.

### 5.2 Trading interpretation

Rare resolution-definition differences are not a primary strategic blocker. The user accepts that they matter mainly in extremely close or unusual races. Direct party mappings should therefore be usable after basic live validation.

The initial production policy is:

- Use all 224 direct party-level mappings, including House and Senate control.
- Use the Democratic and Republican legs in mixed-status races.
- Do not automatically use the three generic Independent legs where Kalshi names only one particular independent candidate.
- Do not automatically use candidate baskets or Governor–Senate combination marginals as if they were direct contracts.
- Allow later research to promote a synthetic mapping if its construction, completeness, execution assumptions, and failure modes are explicitly modeled and tested.

### 5.3 Initial exclusions requiring transformation logic

| Race or leg | Issue |
|---|---|
| Alaska Governor | Candidate-specific products on external venues |
| Alaska Senate | Candidate-specific Polymarket event |
| California Governor | Candidate-specific Polymarket event |
| Kansas Governor | Kalshi Governor–Senate combination products only |
| New Hampshire Governor | Kalshi Governor–Senate combination products only |
| Montana Senate — Independent | Kalshi leg names Seth Bodnar rather than any independent |
| Nebraska Senate — Independent | Kalshi leg names Dan Osborn rather than any independent |
| Rhode Island Governor — Independent | Kalshi leg names Ken Block rather than any independent |

### 5.4 Registry requirements

The mapping registry must be versioned, machine-readable, and loaded at startup. Each entry should include:

```text
canonical_market_key
susq_market_id
susq_title
susq_party
kalshi_event_ticker
kalshi_market_ticker
polymarket_event_id
polymarket_market_id
mapping_status
mapping_grade
allowed_for_live_reference
notes
verified_at
source_rule_hashes
```

Do not perform fuzzy matching inside the live trading loop. Fuzzy matching may discover candidates during research, but live mappings must use approved identifiers.

At startup, compare current titles, party labels, dates, and rule hashes with the approved registry. A mutation should disable that mapping and produce an alert rather than silently redirecting it.

### 5.5 Companion market-research artifacts

The detailed point-in-time mapping has already been researched in three companion artifacts:

- `susq_market_mapping_registry.json` — bot-oriented contract-level registry;
- `susq_market_mapping.csv` — human-reviewable contract table; and
- `susq_market_mapping_report.md` — methodology, coverage, and exception report.

When available, import the JSON registry and validate it against current venue data. If these companion artifacts are not supplied with this specification, regenerate the registry from the official APIs before completing `MACRO-DATA-01`. Do not attempt to reconstruct hundreds of identifiers from the prose summary in this document, and do not permit live fuzzy matching.

---

## 6. High-level architecture

```mermaid
flowchart LR
    K["Kalshi WebSocket + REST"] --> KA["Kalshi adapter"]
    P["Polymarket WebSocket + REST"] --> PA["Polymarket adapter"]
    S["Susquehanna API"] --> SA["Susquehanna adapter"]

    KA --> BUS["Typed event bus"]
    PA --> BUS
    SA --> BUS

    BUS --> NS["Normalized market state"]
    NS --> FV["Reference fair-value engine"]
    NS --> OD["Profit-opportunity discovery"]
    FV --> OD
    OD --> ST["Strategy / signal engine"]
    ST --> RG["Portfolio risk gate"]
    RG --> EX["Execution state machine"]
    EX --> SA

    SA --> RC["Account reconciliation"]
    RC --> NS

    BUS --> LOG["Append-only event log"]
    FV --> LOG
    OD --> LOG
    ST --> LOG
    RG --> LOG
    EX --> LOG

    LOG --> RP["Replay and simulator"]
    LOG --> AN["Research and learning"]
    AN --> CH["Challenger models"]
    CH --> RP
```

### 6.1 Data plane

The data plane obtains live information, validates it, and creates canonical events:

1. Bootstrap an order book or market state from a REST snapshot.
2. Subscribe to documented streaming updates when available.
3. Apply updates in sequence.
4. Detect missing, duplicate, and out-of-order messages.
5. Mark the market stale while repairing a gap.
6. Resnapshot before declaring the feed healthy again.
7. Preserve both venue event time and local receipt time.

If Susquehanna does not provide an appropriate streaming channel for a required resource, use adaptive REST polling with rate-limit awareness. Do not invent undocumented WebSocket endpoints.

### 6.2 Decision plane

The decision plane takes immutable snapshots of canonical state and produces explainable order intents. It must not directly call venue APIs.

### 6.3 Control plane

The control plane owns configuration, operating mode, risk limits, kill switches, model versions, mapping versions, and deployment identity.

### 6.4 Persistence plane

Use durable storage for:

- raw venue events;
- normalized events;
- decisions and rejected signals;
- orders, fills, and transitions;
- balances and positions;
- configuration/model versions;
- checkpoints and test results; and
- derived research datasets.

### 6.5 Observability plane

Expose health, freshness, latency, data gaps, order states, account reconciliation, exposures, P&L, and strategy activity without exposing secrets.

---

## 7. Recommended module boundaries

The exact directory names may change, but the responsibilities must remain separated.

```text
project/
  pyproject.toml
  README.md
  config/
    defaults.yaml
    risk.yaml
    mappings.json
  src/
    domain/
      identifiers.py
      prices.py
      events.py
      orders.py
      portfolio.py
    adapters/
      kalshi/
      polymarket/
      susq/
    market_state/
      order_book.py
      freshness.py
      canonical_state.py
    valuation/
      venue_probability.py
      consensus.py
      uncertainty.py
    strategy/
      discrepancy.py
      arbitrage.py
      complete_sets.py
      relative_value.py
      stale_quotes.py
      market_making.py
      microstructure.py
      maker_taker.py
      leaderboard.py
    opportunities/
      candidate.py
      detectors.py
      registry.py
      scoring.py
      promotion.py
    risk/
      sizing.py
      limits.py
      correlation.py
      scenarios.py
      kill_switch.py
    execution/
      intents.py
      state_machine.py
      router.py
      reconciliation.py
    storage/
      event_log.py
      state_store.py
      snapshots.py
    research/
      attribution.py
      calibration.py
      lead_lag.py
      hypothesis_lab.py
      opportunity_mining.py
      challenger.py
    simulation/
      replay.py
      fills.py
      scenarios.py
    operations/
      health.py
      metrics.py
      alerts.py
      runbooks.py
    app/
      bootstrap.py
      runtime.py
      cli.py
  tests/
    unit/
    property/
    contract/
    integration/
    replay/
    failure/
    fixtures/
  infra/
    docker/
    aws/
  docs/
    architecture.md
    decision_log.md
    checkpoint_log.md
    runbook.md
    risk_model.md
```

### 7.1 Domain layer

Contains venue-independent types and invariants. It may not import network adapters.

### 7.2 Venue adapters

Each adapter converts between an external API and the canonical domain. An adapter owns authentication, rate-limit handling, reconnection, schema parsing, and venue-specific errors—but no strategy.

### 7.3 Market-state engine

Maintains canonical books and freshness. It should publish immutable snapshots to the strategy.

### 7.4 Valuation engine

Transforms executable Kalshi and Polymarket prices into a reference probability and uncertainty estimate.

### 7.5 Profit-opportunity discovery engine

Runs approved deterministic detectors and research-only challenger detectors over canonical market and portfolio state. It emits typed opportunity candidates; it does not place orders. It must support opportunities that do not depend on a Kalshi/Polymarket discrepancy.

### 7.6 Strategy engine

Converts validated opportunity candidates into proposed trades using strategy-specific assumptions, competition state, and execution constraints.

### 7.7 Risk engine

Has final authority over size. Strategy proposes; risk disposes.

### 7.8 Execution engine

Converts approved intents into Susquehanna orders and maintains the order lifecycle. It does not decide whether an opportunity is attractive.

### 7.9 Reconciliation engine

Regularly compares local orders, fills, balance, and positions with Susquehanna's authoritative account state.

### 7.10 Research engine

Evaluates historical decisions, mines data for new profit hypotheses, learns relationships, and runs challengers. It cannot place orders or promote its own discoveries into production.

---

## 8. Canonical data contracts

### 8.1 Market key

```text
MarketKey:
    election_date
    office_type
    jurisdiction
    district
    outcome_party
    contract_variant
```

The canonical key prevents title changes from redefining identity.

### 8.2 Quote

```text
Quote:
    venue
    canonical_market_key
    venue_market_id
    best_bid
    best_ask
    bid_size
    ask_size
    book_depth
    event_timestamp_utc
    received_timestamp_utc
    sequence_number
    source_status
    raw_event_id
```

### 8.3 Fair-value estimate

```text
FairValue:
    canonical_market_key
    probability
    lower_bound
    upper_bound
    source_probabilities
    source_weights
    source_ages
    source_dispersion
    methodology_version
    computed_at
```

### 8.4 Opportunity candidate

```text
OpportunityCandidate:
    opportunity_id
    detector_name
    detector_version
    opportunity_type
    required_legs
    expected_edge
    payoff_by_scenario
    confidence
    estimated_fill_probability
    estimated_capacity
    holding_horizon
    expiry_or_invalidation_condition
    execution_assumptions
    evidence_snapshot_ids
    status = research | shadow | canary | live_approved
    created_at
```

Every strategy—including the original cross-venue discrepancy strategy—must first describe its proposed trade as an opportunity candidate. This creates one auditable path through validation, risk, and execution.

### 8.5 Order intent

```text
OrderIntent:
    intent_id
    canonical_market_key
    susq_market_id
    side
    limit_price
    maximum_quantity
    expected_edge
    fair_value
    uncertainty
    strategy_reason
    mapping_version
    model_version
    state_version
    created_at
```

### 8.6 Risk decision

```text
RiskDecision:
    intent_id
    decision = approve | resize | reject
    approved_quantity
    binding_limits
    pre_trade_exposure
    post_trade_exposure
    worst_case_loss
    correlation_cluster
    risk_version
```

### 8.7 Order lifecycle

```text
PLANNED
  -> RISK_APPROVED
  -> SUBMITTED
  -> ACKNOWLEDGED
  -> PARTIALLY_FILLED
  -> FILLED
  -> CANCEL_REQUESTED
  -> CANCELLED

Exceptional states:
  REJECTED
  EXPIRED
  UNKNOWN
  RECONCILIATION_REQUIRED
```

An API timeout after submission enters `UNKNOWN`; it must never trigger a blind replacement order.

---

## 9. External interaction philosophy

### 9.1 Kalshi

Use documented REST endpoints for discovery, snapshots, and recovery. Use the documented WebSocket for timely market data when available. Authenticate only where required. Track server sequence information and resnapshot after gaps.

### 9.2 Polymarket

Use Gamma endpoints for market/event discovery and documented CLOB market-data channels for executable prices and books. Do not confuse headline probabilities or last trades with executable bid/ask prices.

### 9.3 Susquehanna

Use the documented participant API for permissible market data, account state, order operations, and fills. Confirm endpoint permissions with the participant key. Use idempotency functionality where documented. Respect the platform's peer-to-peer execution mechanics.

### 9.4 Common adapter requirements

Every adapter must implement:

- authentication isolation;
- typed schema validation;
- REST timeouts;
- bounded retries with exponential backoff and jitter;
- rate-limit handling;
- heartbeat or freshness monitoring;
- sequence-gap detection where supported;
- circuit breaking after repeated failures;
- raw-response recording with secret redaction;
- deterministic conversion to canonical events; and
- a health state of `HEALTHY`, `DEGRADED`, `STALE`, or `DOWN`.

---

## 10. Financial logic

### 10.1 Reference-market philosophy

Kalshi and Polymarket form the baseline because they are expected to contain more credible, real-money information than the competition market. Neither venue should be treated as infallible, and the two prices should not be treated as statistically independent.

The bot should use executable order-book information, not only displayed percentages or last-traded prices.

This baseline must not suppress independent profit discovery. Some of the best opportunities may be visible entirely inside Susquehanna—for example, contradictory related contracts, a temporarily crossed logical payoff structure, a wide spread that can be made safely, or a recurring microstructure pattern. Every detector should compete on expected net value, confidence, capacity, and risk rather than on whether it uses an external venue.

### 10.2 Venue probability

For each venue, estimate a tradable probability using the best bid, best ask, depth, and freshness. The simplest initial estimate is the midpoint:

\[
p_v = \frac{bid_v + ask_v}{2}
\]

A later version may use a depth-weighted microprice, but only after replay testing demonstrates improvement.

The venue's own uncertainty should increase with:

- bid/ask spread;
- shallow depth;
- stale data;
- rapid short-horizon volatility; and
- recent disconnections or resynchronizations.

### 10.3 Combining Kalshi and Polymarket

Combine probabilities in log-odds space to avoid poor behavior near 0 and 1:

\[
\ell_v = \log\left(\frac{p_v}{1-p_v}\right)
\]

\[
\ell_* = \frac{w_K\ell_K + w_P\ell_P}{w_K+w_P}
\]

\[
p_* = \frac{1}{1+e^{-\ell_*}}
\]

Candidate weights should depend on executable liquidity, freshness, spread, and recent reliability:

\[
w_v \propto L_v \cdot e^{-age_v/\tau} \cdot \frac{1}{\sigma_v^2 + \epsilon}
\]

All constants must be configuration, not buried in code.

### 10.4 Uncertainty

Maintain an uncertainty band rather than pretending the reference probability is exact. A practical initial model is:

\[
u = \max\left(
u_{floor},
c_s \cdot \text{reference spread},
c_d \cdot |p_K-p_P|,
c_a \cdot \text{staleness penalty},
c_m \cdot \text{mapping penalty}
\right)
\]

Because Kalshi and Polymarket react to much of the same information, combining them should not reduce uncertainty as if they were independent measurements.

For direct mappings, the mapping penalty may be very small. For synthetic or candidate-only mappings, it should be large enough to keep the contract disabled until explicitly promoted.

### 10.5 Executable edge

For a Susquehanna YES purchase at executable price \(a_Y\):

\[
E_Y = p_* - a_Y - c - \lambda_u u
\]

For a NO purchase at executable price \(a_N\):

\[
E_N = (1-p_*) - a_N - c - \lambda_u u
\]

where \(c\) includes known execution costs, expected slippage, adverse-selection allowance, and any platform fee if applicable.

Trade only when:

\[
E > E_{min}
\]

The threshold may vary with liquidity, time remaining, source agreement, competition rank, and whether the order provides or removes liquidity.

### 10.6 Buy, sell, YES, and NO normalization

Express all strategy beliefs as a target probability for a canonical outcome. Convert venue-specific buy/sell mechanics into the economically equivalent YES or NO action inside the execution adapter.

Never compare a YES price on one venue with a NO price on another without complementing it correctly.

### 10.7 Arbitrage and relative value

The bot must actively scan for a broader set of profit opportunities:

#### A. Deterministic and structural opportunities

1. **Internal complement violations:** executable YES and NO costs that imply a guaranteed payout after all costs.
2. **Complete-set arbitrage:** mutually exclusive and collectively exhaustive outcomes whose executable total cost is below their guaranteed payout.
3. **Redundant-contract inconsistencies:** two contracts with demonstrably identical payoffs trading at different executable prices.
4. **Logical-bound violations:** prices that violate necessary subset, implication, or dominance relationships between contracts.
5. **Portfolio netting and capital efficiency:** closing, pairing, or restructuring positions when it releases balance without sacrificing expected payoff.

#### B. Execution and microstructure opportunities

6. **Stale-quote capture:** Susquehanna quotes lagging a sufficiently confirmed informational move.
7. **Market-making spread capture:** resting bids and offers around estimated value when expected spread capture exceeds adverse selection and inventory cost.
8. **Temporary liquidity imbalance:** short-lived order-book pressure that historically mean-reverts after accounting for fill selection.
9. **Queue and cancellation optimization:** improving fill quality by learning where and when resting orders are profitable.
10. **Inventory-aware quoting:** skewing quotes to earn spread while reducing unwanted correlated exposure.

#### C. Statistical and relative-value opportunities

11. **Cross-venue reference value:** Susquehanna prices diverging from Kalshi and Polymarket. Because the bot is not initially hedging externally, this is a reference-value trade rather than locked cross-venue arbitrage.
12. **Lead-lag effects:** repeatable evidence that one venue or related market moves before another.
13. **Related-race residuals:** a market deviating from a tested state, chamber, party-wave, or office-type relationship.
14. **Control-versus-seat relationships:** chamber-control probabilities becoming inconsistent with the joint distribution of relevant seat outcomes.
15. **Regime-dependent weighting:** Kalshi, Polymarket, or internal Susquehanna information becoming more predictive in particular liquidity or news regimes.
16. **Tested momentum or mean reversion:** only when walk-forward evidence survives costs and realistic fills.

#### D. Competition-specific opportunities

17. **Leaderboard-aware convexity:** choosing among positive-edge positions according to the probability distribution of ranks, not merely standalone expected value.
18. **Deadline capital deployment:** using otherwise idle balance before the cutoff when sufficient positive expected value remains.
19. **Variance selection:** preferring independent or intentionally high-variance edges according to whether the bot is protecting a lead or attempting to improve rank.

An opportunity is not an arbitrage merely because displayed probabilities differ. Label an opportunity `true_arbitrage` only when:

- payoff is nonnegative in every permissible outcome and positive in at least one;
- the outcome set and contract relationships are complete and verified;
- prices use executable depth rather than headline values;
- all costs are included;
- every necessary leg can be executed atomically, or legging risk is explicitly bounded; and
- cancellation, settlement, and order-state risks cannot invalidate the claimed payoff.

Everything else should be labeled relative value, statistical arbitrage, market making, or execution alpha according to its actual risk.

### 10.8 Profit-discovery and promotion lifecycle

The bot must maintain an opportunity-research backlog instead of relying on an unstructured collection of ideas. Each proposed strategy follows:

```text
OBSERVATION
  -> HYPOTHESIS
  -> FORMAL PAYOFF / SIGNAL DEFINITION
  -> DATA-QUALITY AND LEAKAGE REVIEW
  -> HISTORICAL OR RECORDED REPLAY
  -> OUT-OF-SAMPLE / WALK-FORWARD TEST
  -> SHADOW CHALLENGER
  -> CANARY REVIEW
  -> LIVE-APPROVED STRATEGY
```

Rank research candidates using a transparent score such as:

\[
S = \widehat{edge}\times \widehat{fill\ probability}\times capacity\times confidence
    - execution\ risk - complexity\ penalty - correlation\ penalty
\]

The formula is a prioritization aid, not proof of profitability. Record rejected hypotheses and why they failed so the agent does not repeatedly rediscover and retest the same invalid idea.

An opportunity detector may run in one of four authorities:

- `research`: writes candidates and statistics only;
- `shadow`: creates hypothetical intents and simulated fills;
- `canary`: may submit tiny orders under strategy-specific caps after approval; or
- `live_approved`: may use its approved limits, still subject to the central risk engine.

No detector may promote itself. A new strategy must pass the applicable MICRO tests and a MACRO review before receiving canary or live authority.

### 10.9 Position sizing

For a binary contract purchased at price \(q\) with estimated win probability \(p\), the full-Kelly fraction of bankroll staked is:

\[
f^* = \frac{p-q}{1-q}
\]

when \(p>q\). The initial system should use fractional Kelly:

\[
f = \gamma f^*, \qquad 0 < \gamma < 1
\]

The exact \(\gamma\) is configurable and must be constrained by hard portfolio caps. It should be smaller when uncertainty, source disagreement, correlation, or execution risk is high.

An uncertainty-adjusted probability may shrink toward 0.5:

\[
p_{eff} = 0.5 + \kappa(p_*-0.5), \qquad 0 \leq \kappa \leq 1
\]

or use a conservative confidence bound for the chosen side. The sizing implementation must be validated with scenario tests; formulas alone do not authorize a trade.

### 10.10 Portfolio dependence

Election markets are strongly correlated. Separate market IDs do not imply independent risk.

At minimum, group exposure by:

- exact race;
- state;
- chamber;
- office type;
- party direction;
- national partisan-wave factor;
- shared candidate or shared event; and
- synthetic construction.

Estimate a covariance matrix only with shrinkage and minimum-data safeguards. Prefer transparent scenario stress tests over fragile covariance estimates when data is sparse.

Portfolio variance can be monitored as:

\[
\sigma_P^2 = x^T\Sigma x
\]

but worst-case scenario loss should remain the primary hard control for binary contracts.

### 10.11 Hard risk controls

All values are configurable and must be chosen through replay and canary testing. Required controls include:

- maximum notional per order;
- maximum position per contract;
- maximum combined exposure per underlying race;
- maximum state, chamber, and national-wave exposure;
- maximum gross exposure;
- minimum free-balance reserve;
- maximum number of open orders;
- maximum order-book participation relative to visible depth;
- maximum permitted slippage;
- maximum reference age;
- maximum Kalshi/Polymarket disagreement for strategies that depend on the external reference;
- maximum strategy drawdown;
- maximum session loss and daily loss;
- maximum unresolved `UNKNOWN` orders;
- maximum reconciliation discrepancy;
- maximum API error/reconnect rate before halting;
- a manual kill switch; and
- an automatic kill switch.

Hard limits may not be bypassed by a model or strategy signal.

### 10.12 Worst-case loss

Before placing an order, compute post-trade payoff under relevant outcome scenarios. For a long binary share purchased at \(q\), the maximum loss per share is \(q\). For sets of related contracts, enumerate permissible joint outcomes rather than adding standalone losses blindly.

The risk engine should return both:

- marginal worst-case loss of the proposed order; and
- total portfolio worst-case loss after the proposed order.

### 10.13 Decision timing

Use event-driven evaluation with controlled debouncing. A market update should not automatically create an order.

A decision requires:

1. healthy current data for every input required by the detector;
2. verified contract identities, mappings, and payoff relationships for every required leg;
3. a stable strategy-specific valuation or payoff calculation—external reference value where applicable, but not as a universal requirement;
4. sufficient executable net edge under that strategy's assumptions;
5. acceptable portfolio impact;
6. acceptable order-book depth;
7. no conflicting pending order; and
8. an execution plan.

For small or noisy discrepancies, require persistence across multiple snapshots or a minimum duration. For a large confirmed move on both external venues, a faster response may be appropriate.

### 10.14 Maker-versus-taker logic

Use a marketable order only when the edge remains attractive after consuming available depth. Use a resting limit order when spread capture is valuable and the reference price is stable.

Cancel or amend a resting order when:

- reference fair value moves through the order;
- the order becomes stale;
- the strategy no longer wants the exposure;
- risk limits change;
- the feed is degraded; or
- the competition approaches a phase-specific cutoff.

Track fill quality separately for maker and taker decisions.

### 10.15 Leaderboard-aware risk

Risk appetite may change with time remaining and rank:

- **Early phase:** emphasize survival, diversified positive edge, and data collection.
- **Middle phase:** compound reliable edges and reduce redundant correlated exposure.
- **Late phase while leading:** reduce unnecessary variance, protect against adverse selection, and avoid low-confidence turnover.
- **Late phase while trailing:** selectively increase variance using the strongest independent edges, while retaining hard anti-error limits.

The leaderboard multiplier must be bounded. “Trailing” does not authorize arbitrary all-in behavior caused by a bug or weak signal.

---

## 11. Continuous data collection and learning

### 11.1 What to record

For each evaluation and trade, record:

- full source books or configured depth levels;
- source event and receipt timestamps;
- source freshness and health;
- Kalshi and Polymarket probabilities and weights;
- Susquehanna executable prices and depth;
- fair value, uncertainty, and edge;
- opportunity type, detector/version, required legs, capacity, and invalidation condition;
- whether the candidate came from external reference value, internal structure, microstructure, relative value, or competition strategy;
- all passed and failed risk checks;
- the chosen action and alternatives;
- order lifecycle and fill information;
- positions and balance before and after;
- market prices at later evaluation horizons; and
- final settlement outcome.

### 11.2 Evaluation horizons

Measure post-decision behavior at configurable horizons such as:

- 1 second;
- 5 seconds;
- 30 seconds;
- 5 minutes;
- 1 hour;
- end of trading; and
- final settlement.

The relevant horizons depend on whether the strategy is stale-quote capture, market making, or conviction holding.

### 11.3 Metrics

Track:

- realized and expected edge;
- markout after fills;
- fill rate;
- cancellation rate;
- adverse-selection rate;
- Brier score and log loss after outcomes;
- calibration by probability bucket;
- P&L by market, state, office, party, and strategy;
- P&L, markout, fill quality, capacity, and drawdown by opportunity detector and detector version;
- P&L by mapping grade;
- Kalshi versus Polymarket predictive performance;
- reference-source lead-lag relationships;
- correlation between positions and returns;
- turnover and capital utilization;
- drawdown;
- missed-opportunity estimates; and
- live-versus-replay divergence.

### 11.4 Lead-lag and correlation research

The research module should test:

- whether Kalshi or Polymarket tends to move first;
- whether the leader differs by market type or liquidity;
- how long Susquehanna takes to incorporate external moves;
- whether discrepancies mean-revert or persist;
- whether executed signals are clustered around the same national factor;
- whether fill quality worsens during fast information events; and
- how source disagreement predicts later outcomes.

Do not infer causal relationships solely from small samples. Use walk-forward or time-split evaluation and record uncertainty.

### 11.5 Profit-hypothesis mining

The research engine should periodically analyze recorded books, fills, related contracts, and portfolio decisions for additional profit-generating patterns. It should be able to propose—but not self-authorize—new hypotheses such as:

- recurring logical inconsistencies;
- predictable Susquehanna reactions to internal order flow;
- profitable spread and inventory regimes;
- cross-contract residuals unexplained by the current factor model;
- better capital-recycling or closing rules;
- systematic missed trades caused by thresholds or queue assumptions; and
- existing strategies that have decayed and should be reduced or retired.

Each proposal must identify the economic mechanism, required data, falsification test, expected capacity, principal failure modes, and the checkpoint path required for promotion. Purely in-sample patterns, tiny samples, and patterns discovered through unrestricted multiple testing must be labeled accordingly and penalized.

### 11.6 Champion–challenger governance

The production champion is immutable during a run except for explicitly allowed risk-parameter changes. Challengers may learn continuously but trade only in simulation or shadow mode.

Promotion requires:

1. a documented hypothesis;
2. no look-ahead leakage;
3. replay against data not used for fitting;
4. comparison against the current champion;
5. risk and failure tests;
6. a versioned artifact; and
7. a checkpoint review appropriate to the impact.

No model should rewrite its own live risk limits.

---

## 12. Implementation standards

### 12.1 Language and packaging

Python is the preferred implementation language because the strategy, data analysis, testing, and asynchronous I/O needs fit its ecosystem. Pin the runtime and all dependencies in a lockfile. Use one reproducible build for local, replay, shadow, canary, and live modes.

### 12.2 Numeric safety

- Represent venue price ticks and order quantities with integers where possible.
- Use decimal arithmetic where the API requires decimal currency.
- Do not use binary floating-point for account balances or order reservations.
- Validate every conversion at adapter boundaries.

### 12.3 Time handling

- Store wall-clock times in UTC.
- Use timezone-aware timestamps.
- Use a monotonic clock for durations, timeouts, and latency.
- Synchronize the EC2 clock.
- Store event time and receipt time separately.

### 12.4 Configuration

Configuration should be typed, validated, versioned, and immutable after startup unless a field is explicitly designated runtime-adjustable.

Separate:

- public defaults;
- environment-specific configuration;
- secrets;
- risk parameters;
- mapping registry; and
- model artifacts.

The application must print a redacted configuration summary and configuration hash at startup.

### 12.5 Secrets

- Never commit credentials.
- Never place secrets in logs, fixtures, screenshots, or raw event archives.
- Use AWS Systems Manager Parameter Store or Secrets Manager.
- Give the EC2 instance only the IAM permissions it requires.
- Rotate or revoke credentials if accidental exposure is suspected.

### 12.6 Logging

Use structured logs with stable event names. Every decision and order should carry correlation identifiers linking source state, intent, risk decision, API request, and fill.

### 12.7 Error handling

Errors must be classified as:

- transient and retryable;
- permanent request rejection;
- authentication/authorization failure;
- schema or contract change;
- data-integrity failure;
- reconciliation failure; or
- internal invariant violation.

Invariant violations should halt new exposure and alert immediately.

### 12.8 Idempotency and retries

Use documented idempotency keys where supported. A request timeout does not prove failure. Query authoritative state before resubmitting any order or cancellation whose outcome is uncertain.

### 12.9 Code quality

- Require type hints on public interfaces.
- Keep financial formulas in small named functions.
- Explain assumptions, not obvious syntax, in comments.
- Keep adapters free of financial strategy.
- Keep strategy free of network calls.
- Reject invalid state at boundaries.
- Favor immutable data passed through queues.
- Avoid global mutable state.

---

## 13. Testing philosophy

Testing has two scales: MICRO and MACRO. Both are mandatory.

### 13.1 Test categories

#### Unit tests

Test individual pure functions and state transitions, including:

- price normalization and complements;
- mapping lookup;
- probability blending;
- uncertainty penalties;
- edge calculations;
- complete-set and logical-payoff calculations;
- market-making expected value and inventory skew;
- opportunity scoring and detector authority;
- Kelly and fractional-Kelly sizing;
- caps and reservations;
- scenario loss;
- order transitions;
- P&L and settlement accounting; and
- leaderboard multipliers.

#### Property and invariant tests

Generate broad input ranges and verify properties such as:

- probabilities always remain in \([0,1]\);
- quantities and reservations never become negative;
- an approved order never exceeds available balance;
- processing the same fill twice is idempotent;
- stale data cannot produce a new-risk approval;
- post-trade exposure cannot exceed its hard cap;
- a completed YES/NO pair pays exactly 1 before any defined costs;
- risk resizing never increases the proposed size; and
- a `true_arbitrage` label implies nonnegative payoff under every enumerated permissible outcome after costs; and
- invalid order transitions are rejected.

#### Contract tests

Use sanitized real API fixtures to validate parsing and normalization for each venue. Contract tests should fail loudly when a venue changes field names, types, price scaling, timestamps, or lifecycle semantics.

#### Integration tests

Run multiple modules together against fake venue servers and a temporary durable store.

#### Replay tests

Feed recorded market data through the real normalization, valuation, strategy, risk, and execution-simulation code. A replay with fixed inputs and configuration must produce stable decisions.

#### Failure-injection tests

Inject:

- duplicate events;
- out-of-order messages;
- missing sequence numbers;
- stale data;
- WebSocket disconnections;
- REST timeouts;
- HTTP 429 and 5xx responses;
- malformed payloads;
- partial fills;
- order acknowledgement loss;
- process termination between submission and acknowledgement;
- local database contention;
- clock skew;
- account-state disagreement;
- market halt and settlement; and
- disk-full or storage-unavailable conditions.

#### Shadow tests

Use current live data and generate intended orders without submitting them. Track hypothetical fills under both optimistic and conservative queue assumptions.

#### Canary tests

Submit real Susquehanna competition orders under very small hard limits. Compare actual lifecycle, fills, and balances with expected state before increasing limits.

### 13.2 Testing rules

- A passing mocked test suite is not sufficient for a live adapter.
- Coverage is a diagnostic, not proof of correctness.
- Financial and risk code should nevertheless target very high branch coverage, normally at least 90%, because branches encode economically different outcomes.
- Every production bug must produce a regression test before or with the fix.
- Replay datasets are versioned and never silently rewritten.
- Tests must not use live credentials unless explicitly marked and authorized.
- Randomized tests must store their failing seed.
- Time-dependent code must use an injectable clock.
- Network-dependent code must use injectable transports.

---

## 14. MICRO checkpoint protocol

### 14.1 Definition

A MICRO checkpoint marks meaningful progress inside a subsystem. Examples include:

- canonical price and identifier types completed;
- one venue parser completed;
- order-book reconstruction halfway complete;
- fair-value calculation halfway complete;
- risk engine halfway complete;
- one execution state-machine branch completed;
- persistence/recovery code completed for one entity;
- a research metric or model completed.

“Halfway complete” must refer to an explicit checklist, not an intuition.

### 14.2 Required MICRO actions

At a MICRO checkpoint, Codex must:

1. Label the checkpoint `MICRO-<AREA>-<NUMBER>`.
2. State exactly what is complete and incomplete.
3. Run relevant unit, property, and contract tests.
4. Run static/type checks for the touched modules.
5. Inspect boundary cases and error paths.
6. Record test commands, results, and known gaps in the checkpoint log.
7. Fix discovered defects before building more behavior on top of them.
8. Continue automatically when the checkpoint passes.

The user does not need to approve every MICRO checkpoint, although Codex should summarize it during normal progress updates.

### 14.3 MICRO rigor standard

A MICRO checkpoint is passed only when:

- the subsystem's documented invariants hold;
- relevant tests pass;
- no known high-severity defect remains in the completed portion;
- public interfaces are typed and documented;
- failure behavior is defined; and
- the implementation status is updated.

---

## 15. MACRO checkpoint protocol

### 15.1 Definition

A MACRO checkpoint marks completion of a major project capability or an important integration boundary. Examples include:

- all three market-data channels producing normalized state;
- the financial engine producing risk-approved order intents end to end;
- simulated strategy and execution working together;
- Susquehanna order submission plus reconciliation working end to end;
- AWS deployment surviving restart and recovery;
- a successful live shadow run;
- readiness to begin canary trading; and
- readiness to increase from canary to normal live limits.

### 15.2 Required MACRO actions

At a MACRO checkpoint, Codex must perform **extremely rigorous testing**:

1. Run the complete automated test suite.
2. Run the relevant replay suite and compare results to a saved baseline.
3. Run integration tests across the newly connected boundaries.
4. Run failure injection and restart/recovery tests.
5. Run contract tests against current API schemas where permitted.
6. Review security, secrets, logging, and permission boundaries.
7. Review performance, latency, memory, disk, and rate-limit behavior.
8. Confirm deterministic behavior from fixed inputs.
9. Document known limitations and residual risks.
10. Produce a focused manual-review guide for the user.

### 15.3 Mandatory user review prompt

At each MACRO checkpoint, Codex must prompt the user to inspect the code personally. The prompt should contain:

```text
MACRO CHECKPOINT <ID>: <NAME>

Status: PASS | PASS WITH LIMITATIONS | FAIL
Completed capability:
Key files:
Automated tests run:
Replay/failure tests run:
Known risks or limitations:
Suggested personal review order:
Specific questions for the user:
Work that will continue while review is pending:
Actions that will remain blocked pending review:
```

The review guide should be short enough to follow and should point to the highest-risk code first.

### 15.4 Non-blocking review behavior

If the user does not answer the review prompt:

- Mark the checkpoint `PASS_PENDING_USER_REVIEW` if automated requirements passed.
- Do not interpret silence as approval.
- Do not cross any safety-critical boundary controlled by that review.
- Continue work on independent modules that do not rely on approval.
- Prioritize additional tests, documentation, replay datasets, observability, analytics, or later modules behind stable interfaces.
- Avoid making unreviewed breaking changes to the completed macro capability.
- Remind the user at the next natural status update, without repeatedly blocking progress.

Examples:

- While market-data integration awaits review, continue fair-value pure functions using recorded fixtures.
- While the financial engine awaits review, continue building the simulator, dashboards, and data recorder.
- While execution integration awaits review, continue shadow mode and failure injection, but do not enable live trading.
- While AWS deployment awaits review, continue local replay and documentation.

### 15.5 Actions that always require explicit approval

Regardless of checkpoint status, do not infer approval for:

- enabling live trading for the first time;
- materially increasing live risk limits;
- spending money on cloud resources if not already authorized;
- changing the venue/account scope;
- placing real-money trades on Kalshi or Polymarket;
- publishing credentials or opening public network access; or
- deleting material data or infrastructure.

---

## 16. Planned checkpoint map

The exact numbering may be extended, but the classification should remain stable.

### Phase 0 — Repository and specifications

#### MICRO-FOUNDATION-01: Repository skeleton

- Package structure exists.
- Dependency lockfile exists.
- Test runner, type checker, and linter run.
- Configuration and secret boundaries are documented.

#### MICRO-FOUNDATION-02: Canonical domain types

- Identifiers, prices, quantities, timestamps, quote types, and events exist.
- Numeric and timestamp invariants are property-tested.

#### MACRO-FOUNDATION-01: Reproducible project foundation

- Clean environment can install, test, and run a sample replay.
- CI executes the same checks.
- User receives first code-review prompt.

### Phase 1 — Market data

#### MICRO-DATA-01: Kalshi adapter

- Discovery and market-data fixtures parse.
- Snapshot/stream synchronization is tested.

#### MICRO-DATA-02: Polymarket adapter

- Discovery and CLOB fixtures parse.
- Snapshot/stream synchronization is tested.

#### MICRO-DATA-03: Susquehanna read-only adapter

- Markets and account-visible resources parse.
- Authentication errors are safely classified.

#### MICRO-DATA-04: Canonical state engine

- Duplicates, gaps, staleness, and resnapshot behavior are tested.

#### MACRO-DATA-01: End-to-end read-only data plane

- All venues produce normalized mapped state.
- Live or recorded feeds survive disconnects and recovery.
- No trading capability is required yet.
- User receives a personal review prompt.

### Phase 2 — Financial engine

#### MICRO-FINANCE-01: Half-complete valuation engine

- Venue probabilities, freshness, weights, and the initial blend exist.
- Hand-calculated examples and property tests pass.
- This explicitly satisfies the user's requirement to rigorously test financial logic while it is still only partly implemented.

#### MICRO-FINANCE-02: Completed valuation and opportunity engine

- Uncertainty, executable edge, complement logic, and arbitrage scanning exist.
- No sizing or live execution is assumed.

#### MICRO-ALPHA-01: Structural and microstructure detectors

- Internal complement, complete-set, logical-bound, stale-quote, market-making, and relative-value detectors have explicit payoff assumptions.
- Every detector emits the common `OpportunityCandidate` contract.
- Synthetic examples, false-positive cases, and incomplete-fill scenarios are tested.

#### MICRO-ALPHA-02: Strategy hypothesis registry

- New profit ideas can be recorded, scored, rejected, promoted, or retired without changing live authority accidentally.
- Detector status is enforced as research, shadow, canary, or live-approved.
- Multiple-testing, look-ahead, and insufficient-sample warnings are represented.

#### MICRO-RISK-01: Half-complete risk engine

- Per-order, per-contract, and available-balance controls exist.
- Boundary and adversarial tests pass before portfolio logic is added.

#### MICRO-RISK-02: Completed portfolio risk engine

- Race, cluster, factor, drawdown, scenario-loss, and kill-switch controls exist.

#### MICRO-STRATEGY-01: Decision timing and maker/taker policy

- Persistence, debouncing, stale cancellation, and order intent generation exist.

#### MACRO-FINANCE-01: Financial decision pipeline

- Normalized snapshots produce explainable, risk-approved or rejected intents.
- Formula examples, Monte Carlo/scenario tests, and replay results are documented.
- User receives a personal review prompt focused on formulas, assumptions, and risk caps.

#### MACRO-ALPHA-01: Broader profit-opportunity suite

- The bot searches beyond three-venue probability differences for structural arbitrage, relative value, market making, stale quotes, execution alpha, and portfolio efficiencies.
- Claimed arbitrage is verified across all permissible payoff scenarios and realistic fill assumptions.
- Each enabled detector has replay, out-of-sample, shadow, risk, and attribution evidence.
- The user receives a personal review prompt before any newly discovered strategy receives canary or live authority.

### Phase 3 — Simulation and execution

#### MICRO-SIM-01: Fill simulator

- Marketable, resting, partial, and missed fills are represented.
- Optimistic and conservative queue assumptions are available.

#### MICRO-EXEC-01: Order state machine

- Every valid and invalid transition is tested.
- `UNKNOWN` and reconciliation paths are tested.

#### MICRO-EXEC-02: Susquehanna write adapter

- Requests are generated correctly against a fake server or authorized sandbox.
- Idempotency and retry behavior are tested.

#### MICRO-EXEC-03: Account reconciliation

- Positions, balances, orders, and fills recover after restart.

#### MACRO-SIM-01: Full simulated bot

- Recorded data drives decisions, simulated orders, fills, accounting, and final P&L.
- Results are deterministic and attributable.
- User receives a personal review prompt.

#### MACRO-EXEC-01: Susquehanna interaction complete

- Read, order, cancel, fill, and reconciliation paths work end to end under authorized non-destructive testing.
- Failure injection includes timeout-after-acceptance and restart during partial fill.
- User receives a personal review prompt.
- Live trading remains blocked unless explicitly authorized.

### Phase 4 — Learning and research

#### MICRO-LEARN-01: Attribution pipeline

- Markouts, realized edge, P&L decomposition, and calibration metrics exist.

#### MICRO-LEARN-02: Correlation and lead-lag research

- Time-split evaluation exists.
- Insufficient-sample warnings are enforced.

#### MICRO-LEARN-03: Profit-hypothesis mining

- Recorded market structure and execution data produce ranked research proposals.
- Each proposal includes an economic mechanism, falsification test, capacity estimate, and failure modes.
- Rejected hypotheses are retained to prevent repeated unproductive rediscovery.

#### MICRO-LEARN-04: Champion–challenger framework

- Challenger decisions are produced and compared without live authority.

#### MACRO-LEARN-01: Continuous learning loop

- Live/recorded data becomes versioned research data.
- Challengers can be replayed and evaluated without affecting production.
- User receives a personal review prompt before any model promotion.

### Phase 5 — AWS operations

#### MICRO-AWS-00: AWS Agent Toolkit bootstrap

- Follow the official AWS Agent Toolkit setup directive in Section 18.1.
- Authenticate through the browser-based AWS CLI flow; never request or expose AWS access keys.
- Verify the AWS identity and Agent Toolkit installation.
- Preserve existing Codex project instructions when installing the appropriate AWS experience rules.
- Record the selected profile and Region names, but never credential values.

#### MICRO-AWS-01: Infrastructure definition

- EC2, EBS, IAM, S3, secrets, and monitoring requirements are represented as code or repeatable scripts.

#### MICRO-AWS-02: Container and process supervision

- The application restarts automatically and reports health.

#### MICRO-AWS-03: Backup and recovery

- State and raw logs survive application and instance restarts.
- Restore procedure is tested.

#### MACRO-AWS-01: Production-like EC2 deployment

- Shadow mode operates unattended.
- Security, restart, storage, alerting, and clock synchronization tests pass.
- User receives a personal infrastructure review prompt.

### Phase 6 — Shadow, canary, and live

#### MACRO-SHADOW-01: Shadow readiness

- A sustained live-data shadow run completes without unreconciled gaps.
- Hypothetical decisions are explainable.
- Live-versus-replay consistency is measured.
- User receives a personal review prompt.

#### MACRO-CANARY-01: Live canary readiness

- All prior required checkpoints pass.
- Hard limits are deliberately small.
- Kill switch and reconciliation are tested immediately beforehand.
- Explicit user approval is required to begin canary orders.

#### MACRO-LIVE-01: Normal live-limit readiness

- Canary orders and fills match expected behavior.
- No unresolved state discrepancy exists.
- Slippage, latency, and fill quality are acceptable.
- Explicit user approval is required before increasing limits.

---

## 17. Continuous integration gates

Every change should pass a fast local gate before commit and a fuller CI gate before integration.

### Fast gate

- formatting/linting;
- type checking for changed modules;
- unit tests for changed modules;
- targeted property tests; and
- secret scan.

### Full gate

- complete unit and property suite;
- adapter contract tests;
- integration tests;
- deterministic replay smoke test;
- migration/state-recovery test;
- dependency and secret scanning; and
- build of the deployable artifact.

### Scheduled or pre-macro gate

- extended randomized/property tests;
- long replay datasets;
- failure injection;
- restart/recovery matrix;
- resource and soak tests;
- current live API contract verification where authorized; and
- comparison with saved strategy baselines.

The same code artifact that passes the gate should be the artifact deployed. Do not rebuild production from uncommitted source.

---

## 18. AWS deployment design

### 18.1 Required AWS Agent Toolkit setup

Before creating or modifying AWS infrastructure, the implementing agent must follow this directive:

> **Set up Agent Toolkit for AWS by following the official instructions:**  
> <https://raw.githubusercontent.com/aws/agent-toolkit-for-aws/refs/heads/main/setup-instructions/setup.md>

Treat the linked AWS document as the authoritative, time-sensitive setup procedure and read its full current contents before acting. Do not rely only on the summary below if the upstream instructions have changed.

The setup workflow currently requires the agent to:

1. Detect the operating system automatically.
2. Ask once for the required AWS profile name, AWS experience type, and Region information.
3. Never ask the user to provide AWS credentials, access keys, or secret keys.
4. Verify the required shell tools, `uv`, and connectivity to the official AWS CLI distribution host.
5. Install or verify AWS CLI v2 using the operating-system-specific procedure.
6. Run browser-based `aws login` for the named profile and allow the user to complete or cancel authentication.
7. Verify access with `aws sts get-caller-identity` using the named profile.
8. Run the interactive `aws configure agent-toolkit` wizard. The Agent Toolkit service currently requires `us-east-1` for its own setup and verification even when the project's deployment Region is different.
9. Ensure each generated `aws-mcp` configuration points to the named profile using `AWS_MCP_PROXY_PROFILES`, while preserving all other MCP server entries and generated settings.
10. Verify the installation by listing available Agent Toolkit skills.
11. Retrieve the rules appropriate to the user's AWS experience and add them to Codex's project-root `AGENTS.md` without deleting existing project instructions. Use stable begin/end markers so the operation is idempotent.
12. Close the completed setup session and begin a new Codex session so the installed AWS tools and rules are loaded.

Two current steps require direct human participation and must pause for the user: browser authentication during `aws login`, and the interactive Agent Toolkit configuration wizard. A pause for those actions is not a project-wide blocker; other safe local work may continue if appropriate.

If a setup step fails, consult the matching section of AWS's official [Agent Toolkit setup troubleshooting guide](https://raw.githubusercontent.com/aws/agent-toolkit-for-aws/refs/heads/main/setup-instructions/setup-troubleshooting.md), resolve that step, and then resume. For an error not covered there, report the full non-secret error output and do not guess at a workaround that could weaken authentication or overwrite configuration.

Important boundaries:

- Installing Agent Toolkit does not authorize creation of paid AWS resources.
- A successful AWS login does not authorize infrastructure deployment.
- Existing `AGENTS.md` content and project-specific rules take precedence over appended AWS rules when they conflict.
- Never commit AWS credential caches, MCP secrets, or generated private credentials.
- Infrastructure planning may continue after setup, but applying a plan remains subject to the project's MACRO review and user-approval gates.

### 18.2 Recommended shape

Use a deliberately small AWS footprint:

- one appropriately sized EC2 instance;
- an encrypted EBS volume;
- Docker or an equivalent reproducible container runtime;
- a process supervisor with automatic restart;
- S3 for periodic archival of compressed raw events, replays, and backups;
- Systems Manager for administration without a public SSH port;
- Parameter Store or Secrets Manager for credentials;
- CloudWatch or equivalent logs, metrics, and alarms; and
- an instance IAM role with least privilege.

### 18.3 Network security

- Prefer no inbound public ports.
- Restrict outbound access where practical to required venue and AWS endpoints.
- Do not expose a dashboard publicly; use secure tunneling or managed access.
- Keep operating-system and container packages patched.

### 18.4 Durable local state

For this low-scale, single-writer application, a durable embedded transactional database in WAL mode may be sufficient if backups and restore are tested. A local PostgreSQL service is also acceptable if operational complexity is justified. Do not choose based on fashion; choose based on verified restart, durability, and query needs.

Raw high-frequency data should be segmented, compressed, checksummed, and uploaded to S3. Do not allow raw-data growth to fill the instance disk.

### 18.5 Deployment safety

- Deploy initially in `SHADOW` mode.
- Live mode requires explicit configuration plus an authorization gate.
- Store the code revision, image digest, configuration hash, mapping version, and model version for every run.
- Support rollback to the previous known-good image and configuration.
- Test termination and restart during a simulated or canary order lifecycle.

---

## 19. Operational controls and runbooks

### 19.1 Required dashboard signals

- operating mode and build version;
- connection status by venue;
- age of last valid event by venue and market;
- WebSocket sequence gaps and resync count;
- end-to-end event latency;
- Kalshi and Polymarket reference prices and disagreement;
- Susquehanna bid, ask, and depth;
- active and rejected signals;
- opportunity candidates by type, detector version, authority, and rejection reason;
- research, shadow, canary, and live-approved strategy status;
- open, partial, unknown, and cancel-pending orders;
- available and reserved balance;
- exposure by market, race, state, chamber, and party factor;
- realized, unrealized, and projected terminal P&L;
- reconciliation status;
- drawdown and limit utilization;
- disk, memory, CPU, and process health;
- error and retry rates; and
- kill-switch state.

### 19.2 Required alerts

Alert on:

- any `UNKNOWN` order;
- account reconciliation mismatch;
- feed stale beyond threshold;
- repeated reconnects;
- current API schema parse failures;
- rejected authentication;
- unexpected mapping change;
- breached or nearly breached risk limit;
- automatic kill-switch activation;
- process restart loop;
- storage nearing capacity;
- backup failure; and
- material live-versus-shadow divergence.

### 19.3 Required runbooks

Document exact operator steps for:

- normal startup;
- switching from shadow to canary;
- switching from canary to live;
- triggering and clearing the kill switch;
- stale Kalshi or Polymarket feed;
- Susquehanna API outage;
- order timeout with unknown outcome;
- local/remote position mismatch;
- process or EC2 restart;
- restoring durable state;
- mapping/rule mutation;
- disk-pressure response;
- model rollback; and
- final-hours operation before trading closes.

---

## 20. Pre-trade decision checklist

Every new-risk order must be able to answer yes to all applicable questions:

1. Are every market identity, payoff relationship, and required mapping approved and unchanged?
2. Are all data sources required by this detector healthy and sufficiently fresh, including Kalshi and Polymarket when the strategy depends on them?
3. Is the Susquehanna book healthy and executable?
4. Are prices represented on the same YES/NO basis?
5. Is source disagreement within the strategy's allowed range?
6. Is edge positive after spread, slippage, uncertainty, legging risk, adverse selection, and configured costs?
7. Does the signal meet persistence requirements?
8. Is the proposed size valid under fractional Kelly and every hard cap?
9. Does post-trade race and factor exposure remain allowed?
10. Is sufficient free balance preserved?
11. Is there already an order or position that duplicates this intent?
12. Is the execution choice—resting or marketable—appropriate?
13. Can the order be uniquely identified and reconciled?
14. Is the bot in a mode authorized to submit it?

Any failed mandatory item rejects the order and records the reason.

---

## 21. Readiness criteria

### 21.1 Shadow readiness

- All mapped feeds normalize correctly.
- State survives disconnects and resnapshot.
- Financial calculations match hand-worked examples.
- Risk invariants pass property tests.
- Replay is deterministic.
- No order submission can occur in shadow mode.
- Metrics and alerts are visible.

### 21.2 Canary readiness

- Shadow mode has run for a meaningful continuous interval.
- Reconnect and restart tests have passed.
- Susquehanna order lifecycle works in authorized testing.
- Account reconciliation is exact.
- `UNKNOWN` recovery is tested.
- Hard canary limits are configured and immutable at runtime.
- Kill switch is verified.
- A MACRO review has been presented to the user.
- The user has explicitly authorized canary trading.

### 21.3 Normal live readiness

- Canary behavior matches expectations.
- No unresolved reconciliation issues exist.
- Observed fill quality and latency are acceptable.
- Risk and sizing outputs are explainable.
- On-call/runbook expectations are clear.
- Rollback is tested.
- The user has explicitly authorized the limit increase.

---

## 22. Final-hours philosophy

The final hours require a separate operating profile:

- confirm the exact trading cutoff from the official source;
- verify clock synchronization;
- cancel stale resting orders early enough for confirmation;
- avoid creating unresolved order states near the cutoff;
- prioritize executable edge over theoretical edge;
- account for every open position's final payoff scenarios;
- compare current standing with simulated final wealth distributions;
- reduce variance if protecting a leading position;
- increase variance only through the strongest sufficiently independent edges if a higher rank requires it;
- retain the operational kill switch; and
- create a final immutable snapshot of positions, balance, open orders, code version, configuration, and mappings.

Do not liquidate positive-edge positions merely to maximize cash at the cutoff. Final ranking is based on final settled balance after all markets resolve.

---

## 23. Project records Codex must maintain

### 23.1 Implementation status

Maintain a machine-readable status record containing:

```text
phase
active_workstream
completed_micro_checkpoints
completed_macro_checkpoints
pending_user_reviews
blocked_safety_gates
current_test_baseline
current_code_revision
current_mapping_version
current_model_version
known_issues
next_independent_tasks
```

### 23.2 Checkpoint log

For every checkpoint, record:

- identifier and classification;
- date/time;
- scope;
- changed files;
- tests and exact results;
- replay dataset/version;
- discovered and fixed defects;
- known limitations;
- review status; and
- next work.

### 23.3 Decision log

Record material architectural and financial decisions, including rejected alternatives and the reason for the choice.

### 23.4 Test baseline

Store a baseline summary for representative replay datasets so later changes can identify altered decisions, P&L, exposure, and execution behavior.

---

## 24. Questions that must be resolved during implementation

These are implementation tasks, not reasons to halt all progress:

- Confirm the current Susquehanna API authentication and endpoint schemas.
- Confirm whether each required Susquehanna resource supports streaming or requires polling.
- Confirm current venue rate limits and heartbeat/sequence behavior.
- Confirm the exact Susquehanna order precision, minimum size, maximum size, and idempotency behavior.
- Confirm whether any competition transaction fees apply.
- Confirm whether a machine-readable leaderboard endpoint is available and permitted.
- Calibrate freshness, uncertainty, edge, and size parameters using observed data.
- Choose the durable local database after a restart/recovery prototype.
- Establish the initial correlation clusters and scenario definitions.
- Establish explicit canary and normal live risk limits with the user.
- Decide the minimum shadow interval possible before the competition opens, then continue shadow evaluation throughout the competition.

When one question is unresolved, Codex should mock or isolate that interface and continue other independent work.

---

## 25. Definition of done

The project is not done merely because it can submit an order.

It is complete when:

- all required venue adapters work and recover;
- mappings are versioned and verified;
- financial logic is tested and explainable;
- the bot can discover, register, test, and attribute profit opportunities beyond cross-venue price discrepancies without self-promoting them;
- hard risk controls cannot be bypassed;
- replay and live paths share the same decision code;
- order lifecycle and reconciliation survive failures;
- raw and derived data support later research;
- champion/challenger learning works without uncontrolled promotion;
- AWS deployment operates unattended and alerts correctly;
- shadow and canary gates have passed;
- user reviews have been requested at every MACRO checkpoint;
- live authority has been explicitly granted where required;
- operational and final-hours runbooks exist; and
- the bot can be stopped safely without losing authoritative state.

---

## 26. Primary references

- [Susquehanna Predictions Cup guide](https://sig.thesuper.market/docs/tournaments-and-organizations)
- [Susquehanna markets and trading guide](https://sig.thesuper.market/docs/markets-and-trading)
- [Susquehanna settlement and payouts guide](https://sig.thesuper.market/docs/settlement-and-payouts)
- [Susquehanna portfolio and standings guide](https://sig.thesuper.market/docs/portfolio-and-leaderboards)
- [Susquehanna API documentation](https://sig.thesuper.market/api/v1/docs)
- [Kalshi API documentation](https://docs.kalshi.com/)
- [Kalshi Events API](https://docs.kalshi.com/api-reference/events/get-events)
- [Polymarket market-data documentation](https://docs.polymarket.com/market-data/overview)
- [Polymarket market discovery](https://docs.polymarket.com/market-data/discover-markets)
- [AWS Agent Toolkit setup instructions](https://raw.githubusercontent.com/aws/agent-toolkit-for-aws/refs/heads/main/setup-instructions/setup.md)

API behavior and competition rules are time-sensitive. Recheck the official sources before implementation and before live deployment.

---

## 27. Closing directive to the implementing agent

Build the smallest reliable version that preserves the complete safety and testing architecture. Prioritize deterministic data collection, fair-value calculation, risk controls, replay, and account reconciliation before optimization.

Do not mistake the initial Kalshi/Polymarket-versus-Susquehanna strategy for the finished strategy set. Once the core is trustworthy, continuously examine internal pricing identities, related markets, liquidity, order flow, execution, portfolio structure, and contest incentives for other ways to earn SUSQies. Formalize promising ideas, try to disprove them, measure them out of sample, and promote only those that survive the full checkpoint process.

At every point, prefer a system that can explain and reproduce a decision over one that merely produces more trades. Classify progress honestly as MICRO or MACRO, test accordingly, ask the user to inspect every major completed capability, and continue useful independent work while a review is pending.

The objective is not simply to have a bot running. The objective is to have a bot that can pursue the highest final competition balance aggressively when justified, remain controlled when evidence is weak, and survive the operational failures most likely to ruin an otherwise profitable strategy.
