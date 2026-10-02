# Read-only leaderboard monitoring

Run one snapshot:

```sh
uv run susqali monitor-leaderboard
```

Run twelve snapshots, five minutes apart, emitting each reading as JSON:

```sh
uv run susqali monitor-leaderboard --samples 12
```

On the existing AWS worker, use `--instance-role` instead of the local AWS profile.
No new service, port or infrastructure is required. The command reads the
Susquehanna key from Secrets Manager and shares the adapter's read budget.

The view is explicitly scoped to `midterm-elections`, `period=all`, `sort=pnl`,
without a group or archived-season filter. It reports our API-provided rank,
current ranked P&L, the leader's P&L, the third participant's P&L cutoff and signed
gaps to those thresholds. A negative gap means we are ahead of that threshold.
The third row handles competition ranking ties such as 1-1-3. It does not estimate
tie-adjusted prize payouts or the chance of finishing in a prize position.

An unranked account has null rank/P&L/gaps; no zero balance or invented account
performance is substituted. Accounts outside the first 100 rows require one
additional rank-targeted page. Changed totals/ranks, inconsistent ordering,
incomplete pages, wrong scopes and observations taking over 30 seconds fail.
HTTP 409/503 and other errors return nonzero without reusing old readings.

`config/competition.toml` configures the official trading cutoff (November 4,
2026, noon Eastern, 17:00 UTC), observation bound and polling interval. The
interval must be 60–3,600 seconds, and repeated monitoring is bounded to one
hour. The API does not expose a source timestamp or an atomic multi-page snapshot;
the local observation time is not proof of backend freshness.

Each successful reading retains immutable, checksummed replay evidence in
`data/runtime/leaderboard/`, with directory mode 0700 and files mode 0600. Raw
recordings contain profile data and must remain private and uncommitted. Console
output excludes usernames, profile IDs, authentication and raw response bodies.

This is monitoring only. It does not change Kelly sizing, risk appetite, the
100/order and 1,000 combined SUSQie caps, or order authority. Current P&L standings
are not final settled rankings. Rank-aware sizing and portfolio outcome comparison
remain separate research/promotion work.

Official references checked October 1, 2026:

- [Tournament leaderboard API](https://sig.thesuper.market/api/v1/docs)
- [Portfolio and standings](https://sig.thesuper.market/docs/portfolio-and-leaderboards)
- [Competition results and cutoff](https://sig.thesuper.market/docs/tournaments-and-organizations)
