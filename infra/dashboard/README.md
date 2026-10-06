# Authenticated hosted dashboard

Prepared hostname: `susqali.3.145.14.189.nip.io`, using the existing worker's
current public IPv4 address. No domain purchase, extra EC2 instance, load balancer,
Cognito pool, or other paid resource is required. The address depends on nip.io and
must change if EC2's public IP changes after a stop/start. An owned domain can be
substituted later without changing the app.

The new website is prepared, not published by these files. Publication requires
approval of possible additional AWS traffic/CPU usage charges under the user's
standing cost instruction. The selected Region remains us-east-2. The existing
project is on the active PAID plan. Do not assume its remaining credits eliminate
usage charges or that its shared free internet-transfer allowance is unused.

## Access boundary

Caddy 2.11.7 terminates HTTPS on TCP 443 with an automatically renewed certificate
using TLS-ALPN validation; port 80 stays closed. Caddy's admin API is disabled. Only
443 is added to the worker's currently empty ingress rules; 8765 stays loopback-only.
Both web services have memory/CPU/task limits to bound interference with trading.
Pinned official archives are checked against the release's SHA-512 checksums;
`caddy-release.json` records their resulting SHA-256 digests for staging.

Caddy authenticates `owner` and `viewer` with independent hashed passwords. It
strips Authorization before proxying and overwrites the role, Host and Origin
headers. The original public Origin, authenticated owner, and POST method must
match before any /halt request is proxied. The app also requires its secret token.
Viewer pages omit that token, and the app rejects viewer stop requests even with
a valid owner token. No password is committed, logged or put in chat.

The app runs as the existing susqali user and reads the existing journals locally;
there are no additional SSM or venue polls. Only the root-owned, fixed no-argument
halt helper is granted through sudoers. It can set both HALT markers and stop the
two controllers; it cannot resume, liquidate, change risk, or submit an order.
The dashboard service intentionally allows that restricted sudo transition.

## Deployment artifacts and credentials

Create a source archive from the accepted commit including src/, scripts/monitor_bot.py,
and infra/dashboard/. Include the pinned Caddy Linux archive and a SHA-256 manifest.
Stage under the existing bucket's permitted capture/releases prefix, verify the
manifest on the worker, and extract into a new /opt/susqali/dashboard/releases
revision. Reuse the accepted 95d2671 Python/dependency environment with PYTHONPATH
pointing to this dashboard release's checked source. Do not replace or restart the
trading release.

Generate independent strong owner/viewer passwords privately. Save them mode 0600
in ignored data/private/dashboard-access.txt on the Mac. Transfer only the hashes
to /etc/susqali-web/credentials.env (root-owned mode 0600), together with
SUSQALI_DASHBOARD_DOMAIN. Never put plaintext passwords in SSM parameters or output.
Create the unprivileged susqali-web service user and its private certificate storage
at /var/lib/susqali-web. Install the root-owned helper and its exact sudoers grant,
validate sudoers, validate Caddy with the installed environment, and verify both
systemd units before starting or enabling them. Root configuration and the release
must not be writable by either service user.

Start the dashboard/proxy behind the closed firewall first. Verify anonymous 401,
owner/viewer access, role spoof denial, and Origin/token denial without activating
the actual halt helper. Then open TCP 443 and verify the public certificate/login.
Keep access tests' Authorization and cookie/header values out of output.

## Verification and rollback

Before publishing, the full local gate and CI must pass. Local end-to-end Caddy
validation uses synthetic credentials, a temporary CA with trust installation
explicitly disabled, and a fake halt callback: anonymous requests return 401,
viewers cannot obtain the nonce or halt even with a forged role header, bad
Origin/token requests return 403, and an authorized owner fake halt returns 202.
Remote real stopping is not a deployment test; the user activates it when needed.

Rollback: close only the newly added 443 ingress rule, stop/disable
susqali-web.service and susqali-dashboard.service, and retain the private journals
and existing trading units. Website rollback must not clear HALT or restart a bot.
The local Mac monitor remains available independently.

Official references: [Caddy authentication](https://caddyserver.com/docs/caddyfile/directives/basic_auth),
[Caddy reverse proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy),
[Caddy ACME](https://caddyserver.com/docs/caddyfile/directives/tls),
[nip.io](https://nip.io/), and [AWS usage pricing](https://aws.amazon.com/ec2/pricing/on-demand/).
