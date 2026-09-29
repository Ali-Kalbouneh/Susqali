# foundation-v1

Hand-authored synthetic data; no venue responses, credentials, or account data.
Names identify an example race only; market IDs intentionally use a demo namespace.
Six rows contain five unique quotes and one identical retransmission.

With the default 5,000 ms age bound, the expected unique-event reasons in order are:

1. `demo:1`: observed (healthy, two-sided, age 1 second).
2. `demo:2`: stale_or_unhealthy (source age 12 seconds).
3. `demo:3`: incomplete_book (no ask).
4. `demo:4`: stale_or_unhealthy (source down).
5. `demo:5`: observed (healthy, two-sided, age 1 second).

The duplicate produces no second observation. Counts: 2 observed, 3 rejected,
1 duplicate, 0 orders. This is a normalization/observation smoke test, not a
profitability backtest, trading decision pipeline, fill simulator, or proof of
venue contract compatibility. Never silently replace the fixture or baseline;
create a new version and explain any changed outputs.
