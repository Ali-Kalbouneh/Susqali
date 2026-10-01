# Review-only AWS operations

Nothing in this directory has been deployed. The standing no-deployment and
no-live-order limits remain in force. Use the existing project Region us-east-2;
confirm it in AWS Settings > View all projects > Overview > Additional Info >
Region before any separately approved deployment.

`shadow.json` defines one EC2 worker, retained encrypted EBS state, a private
versioned encrypted S3 archive, a scoped Secrets Manager read role, Systems
Manager access, retained CloudWatch logs and an EC2 status alarm. Encrypted alert
publishing uses a retained customer-managed KMS key with scoped CloudWatch access
and a topic policy limited to this alarm. It creates no
inbound security-group rule and uses no SSH key. Existing VPC, outbound-capable
subnet, compatible x86_64 AMI and existing secret ARN are required inputs. All
resources are conditional on the selected Region. Wrong-Region submissions
produce no resources; a future deployment wrapper must reject them explicitly.

The alarm SNS topic has no subscriber. Log shipping, application alarms, custom
KMS decrypt permissions when applicable, service installation, clock checks and
end-to-end alert delivery remain deployment acceptance work. HTTPS outbound is
currently unrestricted because venue addresses change. No NAT gateway or new
network is created by this template. Cost review and the project's paid-plan
status must be checked before deployment.

The systemd unit is a reviewable process-supervision definition, not an installed
service. Prepare an unprivileged `susqali` user, mount the encrypted retained
volume at `/var/lib/susqali`, and install a tested immutable release under
`/opt/susqali/releases/<revision>`. Install Python from `.python-version`, uv
0.12.20 and AWS CLI v2; run `uv sync --locked --no-dev` in that release. Advance
`/opt/susqali/current` only after the shared checks, fresh-wheel smoke and restore
tests pass. Keep the previous release for rollback. No credentials belong in the
release or systemd environment. `--instance-role` uses AWS CLI's credential chain;
the unit removes human credential environment variables and points shared
credential/config files at `/dev/null`.

The worker runs in shadow mode, reconnects through bounded 60-second segments,
and starts a new segment after process restart. It never resumes synchronization
from saved quotes. Canonical journals retain source/receipt times, gap events and
blocked evaluations; original raw wire recording is not implemented. Each
completed segment exports replay JSONL and creates a verified SQLite backup.
An unfinished segment survives a crash and must be checked with `verify-journal`
and `replay-capture` before archival. Successful restart does not approve mappings
or confer real account reconciliation.

## Local validation and recovery

Run `uv tool run --from cfn-lint==1.57.1 cfn-lint infra/shadow.json` for local schema
validation; it does not call CloudFormation or create a stack. Linux systemd
installation/reboot checks are still required because the development host is
macOS. No Docker runtime is available on this host.

Stop a worker before restoring account state. Preserve the original journal.
Copy a completed `backup-*.sqlite3` to a new directory, run `susqali verify-journal`
and `susqali replay-capture` on the copy, and compare the reported chain/replay
digests with the original segment's health summary. Restart with fresh venue
snapshots. Do not restore secrets, credential caches or raw account responses.

For a future approved S3 archive, compress verified completed segments, record
SHA-256 digests in a manifest, upload beneath the role's `capture/` prefix, then
download to a separate restore directory and repeat verification. Do not delete
local files until a remote restore has passed. No archival uploads are performed
by the current worker. It fails closed when less than 1 GB disk reserve remains.

Local archival is executable today: `susqali archive-journal source.sqlite3
capture.zip`, then `susqali restore-journal capture.zip fresh-directory`.
The bundle has bounded, fixed member names, manifest checksums, a verified SQLite
chain and an exact replay-export comparison. Restore never overwrites a directory.

`susqali check-health /var/lib/susqali/capture` exits nonzero for a missing,
malformed, future or more-than-180-second heartbeat, or low disk space. Heartbeat
means a segment was durably completed, not healthy market coverage or trading
readiness. Inspect per-venue counters and gaps separately. Clock synchronization
must pass `chronyc tracking` before the service is enabled; stop the service on
clock skew, unresolved account discrepancies, corrupted state or failed backups.

The template and unit are preparatory artifacts. MICRO-AWS-02/03 and
MACRO-AWS-01 are not complete until Linux restart, retained-volume recovery,
archive restore, clock synchronization and visible alert tests pass under a
separately authorized deployment.

## Authorized deployment revision — 2026-10-01

The user's D046 instruction authorizes completing AWS shadow deployment. It
supersedes the earlier no-deployment restriction; live orders remain disabled.
The completed template adds an encrypted internal SQS alert inbox and a retained,
private CloudTrail audit bucket/trail restricted to the selected Region. This
requires no external notification recipient. The initial preflight has only
90-day event-history auditability; the deployed trail supplies durable retention.

Pinned cfn-lint 1.57.1 and Guard 3.2.1 local checks pass. Five official Guard
rules are vendored at an immutable revision under `infra/guard/`. Local checks
are distinct from CloudFormation account-aware validation and actual runtime
acceptance. The original sections above describe preparatory status; deployment
and operating evidence is recorded below and in the project checkpoint log.
