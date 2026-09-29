# Phase 0 architecture

One installable package, `susqali`, has explicit internal boundaries:

- `domain`: immutable values and invariants, without network/storage imports.
- `operations`: strict public configuration and structured-output redaction.
- `research`: offline validation of the original mapping JSON and CSV.
- `simulation`: deterministic replay of synthetic canonical input.
- `app`: CLI composition; public configuration is validated before any command.

Venue adapters, market-state reconstruction, valuation, opportunities, strategy,
risk approval, execution, storage, and infrastructure will be added at their
specified checkpoints. Empty implementations are not represented as capabilities.
There is no order-creation endpoint, HTTP client, credential loader, server, or
order-submission entry point in Phase 0. SHADOW is a recognized configuration mode;
recognizing it does not implement a live-data shadow runner.

## Configuration and secrets

`config/defaults.toml` and `config/risk.toml` are public, versioned inputs. Parsing
rejects unknown/missing fields, wrong types, unsupported modes, nonfinite amounts,
and any nonzero exposure caps. Dataclasses are frozen. `BOT_MODE` is the only
environment override; live and canary are rejected even if explicitly requested
through it. Credential environment variables are ignored. No `.env` auto-loading
or interpolation occurs. No approval flag in a file can enable trading.

The startup JSON is an explicit allow-list and includes a SHA-256 of normalized
effective public configuration. Identical effective settings produce the same
hash. Diagnostic failures expose stable categories, not input values, paths, or
exception text. Recursive structured redaction is defense in depth; arbitrary
free-text logging is not a supported secret boundary.

## Mapping audit limits

The artifact validator checks identifiers, duplicates, counts, statuses, the
grade/exclusion relationship, and every CSV-exported field against JSON. Its
SHA-256 identifies artifact bytes; it is **not** a resolution-rule checksum.
`live_approved` is always zero. Rule refreshes, authoritative canonical keys,
venue contract tests, and schema-approved live mappings belong in Phase 1.

## Testing and builds

The runtime uses only Python's standard library. Python is pinned in
`.python-version`; direct development dependencies and the backend have exact
versions, with hashes and transitive pins in `uv.lock`. Local and CI use
`scripts/check.py`; `--locked` rejects manifest/lock drift. Hypothesis uses a
deterministic profile and prints reproduction blobs for failed examples.

Unit and integration tests block socket connections. This is a test guard, not an
operating-system security sandbox. The offline secret scanner covers tracked and
non-ignored new files; its limited patterns do not prove arbitrary secret absence.
Real credentials, raw account captures, databases, and infrastructure state remain
outside Git. Deployment, venue data, and real financial decisions are not tested
by the foundation suite.

## Foundation replay

`domain/values.py` defines exact prices, quantities, identities, and UTC timestamps;
`domain/events.py` defines immutable quotes. Venue precision and economic contract
identity remain adapter responsibilities. `simulation/replay.py` reads canonical
synthetic JSONL, enforces version/type/size limits, checks duplicates, sequence
continuity and evaluation chronology, and produces observation diagnostics.
The six-row fixture and its expected output digest are versioned under `tests/`.

No wall clock or global random source enters the replay result. Each event carries
evaluation time. Output includes configuration/input/result hashes and a replay
logic version. Conflicting duplicates, malformed records, clock reversal, and
sequence gaps reject the full run. Unhealthy, stale, future, or incomplete quotes
cannot count as usable observations. An observation does **not** approve an order.

The reader is bounded at 5 MB / 10,000 input records. The result uses memory
proportional to this bounded input; this is not a production recorder. Restart
verification currently means restarting the process and replaying immutable input.
Durable account state, migrations, and restart during order submission are absent
and remain later checkpoints. `scripts/wheel_smoke.py` tests the built wheel in a
fresh temporary environment, outside the source directory, with no runtime dependencies.
