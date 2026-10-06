# AWS shadow operations

The `susqali-shadow` stack is deployed in the selected Region **us-east-2** under
D046 (2026-10-01). The project is on an active paid plan. All order creation and
external execution remain disabled. Use AWS Settings > View all projects >
Overview > Additional Info > Region to confirm the selected Region.

## Deployed boundaries

`shadow.json` defines one t3.small EC2 worker, encrypted retained EBS state,
private encrypted versioned S3 archives, scoped existing Secrets Manager access,
Systems Manager access, 14-day CloudWatch logs and five alarms. No inbound ports,
SSH key, public application service, NAT gateway or new VPC is created. IMDSv2
is required. Regional resources stay in us-east-2. CloudTrail writes to a separate
private retained audit bucket unavailable to the worker. Internal encrypted SNS
notifications reach a retained SQS inbox; no external recipient is configured.

`bootstrap.sh` mounts only the explicitly supplied retained volume and installs
an immutable manifest/checksum-verified release with hash-locked dependencies.
Each release is at `/opt/susqali/releases/<commit>`, selected by `/opt/susqali/current`.
It runs as the unprivileged `susqali` system user. Python 3.13 and uv 0.12.20 are
pinned. No credentials are placed in releases or environment files. Systemd
removes human AWS credential variables and ignores shared credential/config files;
the application uses the instance role and retrieves secrets into memory.

`infra/susqali-capture.service` restarts on failure and checks the mounted data
volume. `susqali-maintenance.service` and its timer run from tested immutable
application release code. The bootstrap waits for current maintenance before switching
the shared release and restarts the timer even on exit. The release bundle must include
`scripts/maintain_shadow.py` and both maintenance units. The timer uploads a completed, verified canonical journal archive,
downloads it into a fresh private directory and verifies its checksums, chain and
exact replay-export equality. Only after this succeeds does a private upload
receipt appear. Old local files are retained for at least 24 hours and remote
restore is repeated immediately before deletion. Current/unverified segments and
original source evidence are never pruned. Recovery files are bounded at 50 MB.

Health reports contain numeric heartbeat, archive verification, feed freshness
and free-space values. Metric filters produce `Susqali/Shadow` metrics and alarms
use two breaching observations in three 60-second periods; missing observations
breach. The disk threshold is the existing 1 GB reserve. EC2 status checks have
a separate alarm. A heartbeat means durable segment completion; feed health
requires healthy source and receipt timestamps within five seconds for every
selected market and venue. Neither signal approves mappings or reconciliation.

## Validation and actual evidence

The shared gate passed **1,221 tests**, Ruff, strict mypy, secret scanning,
configuration checks, mapping audit and deterministic replay. Pinned cfn-lint
1.57.1 and Guard 3.2.1 with five pinned official rules pass. CloudFormation
account-aware change-set validation passed before each execution; monitoring
updates replace no worker or retained storage.

The installed release passed every member checksum and an installed-wheel
foundation replay. Chrony uses Amazon Time Sync at 169.254.169.123; measured
skew was under 11 microseconds. The worker is active, running as `susqali`.
A forced process kill triggered automatic restart and retained the complete
pre-crash hash-chain prefix. Remote archive download/restore and CloudWatch
logging succeeded under the worker role. A real missing-heartbeat alarm reached
the internal SQS inbox. CloudTrail confirmed successful S3 delivery.

The initial binary upload and a later extra-newline script transfer failed
checksum verification before activation. The validated release uses ASCII hex
transport, decoding to the exact committed release bytes before extraction.
The maintenance runtime initially failed closed; the explicit shadow override
and exact log-stream ARN were corrected and tested before activation.

## Recovery and remaining acceptance

Preserve the original journal. Download a verified archive into a fresh private
path, run `susqali restore-journal capture.zip fresh-directory`, verify and replay
the restored journal, and compare chain/replay digests with the original evidence.
Never restore credentials or raw account responses. Restart using fresh venue
snapshots rather than saved quotes. An interrupted segment must be verified and
archived separately; maintenance handles completed segment backups.

The worker reconnects through bounded 60-second segments. Canonical journals
preserve source/receipt clocks, gaps and blocked decisions. Private source journals
now retain sanitized Kalshi snapshots/deltas, Polymarket books and Susquehanna REST
books/batches. An actual five-kind segment passed S3 download, restore and exact
source/canonical comparison; control/gap frames and complete wire coverage remain
incomplete. Feed gaps remain visible, all 237 mappings
remain unapproved, and real account reconciliation is false. Reboot/retained-volume
acceptance passed with automatic service/timer startup and identical committed
prefix retention. MICRO-AWS-03 and MACRO-AWS-01 remain incomplete until
complete source retention and the remaining acceptance evidence are established.

Local validation: `uv tool run --from cfn-lint==1.57.1 cfn-lint infra/shadow.json`
and `cfn-guard validate --data infra/shadow.json --rules infra/guard`. These local
checks are distinct from CloudFormation account-aware validation and runtime tests.

Schema-3 archives also preserve a bounded public research-policy snapshot and
previous-segment link. Restore must reproduce the original blocked replay digest
using that saved policy. Maintenance compares the context before verification
receipts and pruning; legacy archives do not gain a policy-history claim. Source
deltas may still depend on earlier segments, and original control-frame coverage
remains incomplete.

### Position-aware controller

`infra/susqali-trading.service` pins tested release `95d2671` and runs repeated
House-party decisions in **shadow mode**. It has no `--execute` flag. Each
10-minute session refreshes mapping rules and account proof; systemd starts the
next session using the same private account journal. Conflicts with the capture
and first-live-stage units prevent simultaneous credential-budget consumers.

Stage and verify that exact release before installing the unit. Create
`/var/lib/susqali/trading` owned by `susqali` with mode `0700`, install the unit,
run `systemd-analyze verify`, reload systemd, and start the service. Inspect
redacted session summaries and replay completed private decision journals as
`susqali`; use read-only SQLite connections while a session is writing.

To halt persistently, create `/var/lib/susqali/trading/HALT` and stop
`susqali-trading.service`. The condition prevents subsequent automatic starts.
To roll back, stop the trading unit and start `susqali-capture.service`; the
original `/opt/susqali/current` release stays available. Removing HALT and
starting the service resumes shadow operation after a new account check.

Repeated **live** submission requires successful canary lifecycle acceptance and
an explicit reviewed unit override adding `--execute`; installing this shadow
unit grants no additional order authority. The existing one-share/one-attempt
first stage remains the path for the initial live lifecycle verification.
