# OPS-4 — IBKR read-only handover candidate

Base: 63a9eac43af6f2eff21240c408d5648d6df44235. No deployment, broker login, existing-session copy,
DNS change, or Hetzner shutdown is authorized. OPS-3 production and staging
Compose files are unchanged. The production DB-only resource stays intact.

## Evidence and configuration

Operator inspected Hetzner: paper gateway 10.45.1g, client ID 2, container
port 4004, host loopback port 4002, settings volume 317 MB. Source image
digest is pinned as reported; registry availability on Contabo remains unverified. Operator image inspection
reported amd64, Entrypoint=null and Cmd=[/home/ibgateway/scripts/run.sh]. No trained model files were found.
Upstream sources:
- https://github.com/gnzsnz/ib-gateway-docker (image documentation)
- https://github.com/gnzsnz/ib-gateway-docker/blob/master/docker-compose.yml
- https://github.com/IbcAlpha/IBC/blob/master/resources/config.ini

IBC documents secondary as yielding to an existing session, read-only API
as blocking submit/modify/cancel, and exit on MFA timeout. Never rely on
session behavior alone to protect the old session. Vendor documents paper
relay port 4004. Operator inspection of the running image templates confirms ReadOnlyApi,
ExistingSessionDetectedAction and ReloginAfterSecondFactorAuthenticationTimeout
map to the corresponding environment variables. Actual broker behavior remains
untested. No VNC, API host ports, proxy labels or custom config.
No automatic MFA retries, no override or blind-trading settings.
The upstream project announces an incompatible controller transition;
do not substitute a floating tag.

## Deliberate startup lock

OPS-4.1 adds a shell preflight rejecting missing approval, non-paper or dual
mode, custom configuration, non-read-only API, overriding sessions, MFA
retries, blind trading, VNC password, missing username, inline password, and
missing/unreadable/empty or overly permissive password files. The Compose
command ALWAYS exits, including when every check passes. There is no vendor
startup invocation in the candidate. The verified future command is
/home/ibgateway/scripts/run.sh. Do not remove the lock or enter real
credentials until separately approved egress enforcement and runtime safety
are verified. Approval is not proof of network enforcement.
No existing OPS-3 backend changes or connection to a real broker in this PR.

## Offline preflight (separately approved, no login)

On Contabo, verify the pinned image can be pulled for linux/amd64 and inspect
only image metadata (never container env values):
```sh
docker image inspect ghcr.io/gnzsnz/ib-gateway@sha256:827d7a5b8454ec19cff2abe0ae6983f15bde4a11c5d5dff4cd74d67ace85a3f2 --format '{{json .Config.Entrypoint}} {{json .Config.Cmd}} {{.Architecture}}'
```
Inspect image scripts and IBC templates using a stopped container or a
network-none container with entrypoint overridden to a harmless shell.
Operator confirmed run.sh passes TWOFA_TIMEOUT_ACTION, can enter dual mode
when DUAL_MODE=yes, and common.sh calls file_env TWS_PASSWORD, envsubst,
unset_env and chmod 600 on generated IBC config. Username-file support
is not confirmed; username remains runtime environment metadata.
Use a Compose file-backed secret at /run/secrets/ibkr_password; no inline
password. OPS4_PASSWORD_FILE specifies an absolute host path outside the
repository for future approved use. Default is a deliberately absent file.
Local Compose file secrets use bind mounts; do not assume uid/gid/mode
remapping works. Verify source ownership and mode 0400 or 0600 and actual
readability by the image user, without printing the contents. Generated
IBC config contains credentials even at mode 0600; restrict host/Docker
access, backups and logs. Use dummy secrets only for offline testing. Never run
vendor startup as part of inspection. Record image ID and manifest digest
separately. Verify licenses and vulnerability review.
Use new gateway settings volume, not the source 317 MB session volume.
Check image ownership and mount behavior; avoid masking installation files.
Store new settings privately, no exports of login/session caches.
Prefer supported secret files; if runtime env is necessary, restrict host
and Docker access and keep logs redacted. Do not pass credentials as build
args or commit them.

## Network and health contract

Separate Raw Compose resource; manual deploy only, no previews or domain.
Create a dedicated external internal bridge named
olbostrade_contabo_broker_private only after verifying no collision.
Create olbostrade_contabo_ibkr_settings only after verifying ownership.
Gateway alone joins a separate external egress bridge. See IBKR_EGRESS.md
for OPS-4.2 offline renderer, topology contract, installation and rollback. No published ports. Verify
actual network Internal flag, membership and host firewall rules; a normal
bridge alone does NOT restrict egress to IBKR. Before activation implement
and test an approved destination/port egress policy using authoritative
IBKR connectivity requirements, including necessary DNS, with deny-by-default.
Do not modify the shared Coolify firewall blindly. Gateway settings may
require additional policy review. DB must remain internal-only.
The candidate health probe checks TCP LISTEN for hex port 0FA4 (4004);
it is not proof of login, API readiness, paper account or read-only state.
Verify probe compatibility on pinned image and use authenticated read-only
API queries after approved login. No real or paper order as a health check.

Future backend attachment requires a separate reviewed configuration:
join only the dedicated broker bridge in addition to the existing internal
network, explicitly permit that exact additional interface while still
rejecting external default routes; verify network identity at host level.
Retain database startup guard unchanged. Set IBKR_HOST=ibkr-gateway,
IBKR_PORT=4004, IBKR_CLIENT_ID=2 only after approved handover and uniqueness
check. Keep execution false, paper mode, and no Alpaca credentials.
Existing ReadOnlyBroker intentionally permits closes/cancellations; it is
not a full no-mutation guarantee. Gateway read-only mode is mandatory and
must be verified. Review backend direct client and reconciliation paths;
consider ib_insync readonly connection option in follow-up without changing
existing Hetzner behavior. No startup on copied production data while old
writers remain active. Market-data internet egress requires separate policy.

## Controlled handover and rollback

1. Review CI and independent approval, exact image contract, network policy,
   private access, settings ownership, approved paper account and MFA plan.
   Use a distinct approved paper account for any earlier test; never attempt
   a competing login to the existing account.
2. Coordinate maintenance window. Reconcile positions, open orders, fills,
   claims and protective exits. Pause new entries with verified controls,
   retain protective exits, resolve exposure with operator approval.
   Do not automatically cancel/flatten. Confirm safe handover, then stop old
   execution writers and gateway only with separate explicit authorization.
   Disable old restart automation/watchdogs during the authorized handover.
3. Take a consistent fresh database backup, verify hash and exact counts,
   restore into empty production DB with app stopped, verify migration
   revision and retained encryption key separately. Never use the old
   rehearsal dump as final snapshot.
4. Only after separate activation PR and approval, start gateway with
   read-only paper settings and human MFA. Verify expected account identity
   without logging it, read-only API checkbox, session conflict behavior,
   read-only account/positions/open-orders queries and no external API/VNC.
   Stop on any mismatch. Do not test order submission against a real broker.
5. Only after approval attach backend with execution disabled; verify
   reconciliation, auth, protective exit plan, stale data handling and
   exactly one authoritative writer. Public ingress/DNS and later execution
   activation are separate decisions. Read-only mode cannot maintain exits.
6. On failure stop only new resources, preserve volumes, reconcile account
   state before any old gateway restart. If new DB writes occurred, reconcile
   and reverse-sync or recover forward; do not restart stale DB blindly.
   Never run simultaneous eligible engines or override an existing session.

## Validation

Use a private temporary dummy password file (mode 0600), set OPS4_PASSWORD_FILE
 to its absolute path, and run docker compose -f docker-compose.coolify.ibkr.yml
--profile paper-handover config --quiet. Do not create the default placeholder.
Run python -m unittest discover -s backend/tests -p test_contabo_ibkr_contract.py
from repository root. Shell tests use temporary dummy files and never invoke
the vendor command. Explicitly targeted profile service
can bypass profile activation but cannot bypass the unconditional startup
lock. Run static tests; verify image metadata offline; test effective network
and health probe with disposable resources before any real activation.
