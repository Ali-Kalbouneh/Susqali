# Kalshi orderbook contract fixtures

These fixtures are sanitized contract examples based on Kalshi's official
Get Events and WebSocket Orderbook Updates documentation (including the
current outer `sending_ts_ms` field), not live captures.
They contain no account data, credentials, or connected-session state. The
event metadata and 2026 capture timestamps are synthetic; the orderbook delta is
adjusted to change an existing YES depth level so the fixture sequence replays
coherently and freshness boundaries can be tested deterministically.

See `docs/api-readiness.md` for the reviewed authentication boundary. Parsing and
replay are offline; Kalshi requires API-key headers to establish a WebSocket
connection, including for public-data channels.
