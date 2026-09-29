# Kalshi orderbook contract fixtures

These fixtures are sanitized contract examples based on Kalshi's official
Get Events and WebSocket Orderbook Updates documentation, not live captures.
They contain no account data, credentials, or connected-session state. The
event metadata is synthetic; the orderbook delta is adjusted to change an
existing YES depth level so the fixture sequence replays coherently.

See `docs/api-readiness.md` for the reviewed authentication boundary. Parsing and
replay are offline; Kalshi requires API-key headers to establish a WebSocket
connection, including for public-data channels.
