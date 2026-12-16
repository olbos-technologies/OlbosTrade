# OPS-3 — Contabo production candidate (not an activation plan)

Do not deploy, merge, change DNS, connect brokers or stop Hetzner under this PR.
Current main is 358bc2d87c0370bd2434dfde8e27c2f85654b3ef. OPS-2 rehearsal restored 49 tables, revision
0046, 369 MB and zero invalid indexes; five exact counts were checked.
A complete snapshot comparison and recorded successful restore exit code remain
outstanding. The existing scratch database must remain offline and preserved.

## Permanent network design

Coolify's normal Compose transformation added its application bridge to backend
and database despite the repository's internal network. Manual disconnects are
temporary. Use Advanced > Docker compose > Compose deployment > Raw (deploy
file as-is), and disable Connect to predefined network, auto deploy and previews.
See https://coolify.io/docs/applications/builds/docker-compose#raw-compose-deployment-for-an-application
(raw mode avoids most modifications, not a guarantee for this installed version).
Inspect actual effective Compose and runtime membership after every recreation.
Do not merge until auto-deploy on BOTH servers is confirmed disabled.
Staging retains frontend ingress only; backend/db now reject startup with more
than one non-loopback interface or an external default route. This is a startup
check, not continuous monitoring or a substitute for host network enforcement.
Production candidate uses only a project-local internal bridge for all services;
no public route or external network, no Caddy, no broker and no host ports.
If Raw mode still adds networks, stop and use an owner-reviewed standalone
Compose deployment with explicit networks instead; never weaken the checks.
Do not manually disconnect after startup to make an unsafe deployment pass.

## Production candidate setup (future approval required)

Use a distinct Coolify production resource, Raw mode, file
/docker-compose.coolify.prod.yml. Do not reuse staging resource or volumes.
Create named external volumes olbostrade_contabo_prod_pgdata and
olbostrade_contabo_prod_models ONLY after verifying they do not already belong
to a different resource. Record volume identity and backups; never prune.
External volumes intentionally fail if absent. Model volume mounts read-only
at the same registry path as Hetzner. Inventory source models privately, copy
only trusted artifacts over authenticated SSH, compare SHA-256 manifests,
preserve permissions and verify model compatibility. Pickle models are code
execution risks; never load unknown artifacts.
Set distinct PROD_* runtime-only secrets (see production.env.example);
DB password >=64 lowercase hex, operator/proxy/dashboard keys independently
generated. Preserve the existing broker encryption key separately in an
encrypted restricted store; do not inject it into this offline candidate.
Review the complete effective production settings against Hetzner, including
risk parameters, account scope and trading capital, before any activation.
Do not copy the whole production env file into Coolify.

The candidate uses a commission profile for backend/frontend and defaults to
DB-only under standard Compose. Coolify profile handling must be tested with
dummy data; do not assume it honors profiles. Backend startup additionally
requires PROD_COMMISSION_APPROVED=yes; never set this on an unreviewed or
restored production dataset. Execution is hard-coded false, gateway absent,
credentials empty and IBKR endpoint loopback port 1. Existing ReadOnlyBroker
allows exposure-reducing closes, so isolation is mandatory. Broker and market
data unavailable is expected. App startup may mutate the DB through scheduler
and reconciliation, so never start it on a production snapshot while Hetzner
is still the authoritative writer. Use disposable identities and empty data for
commissioning. Application auth and Basic Auth required. No public ingress
labels: private access and a later reviewed frontend-only Traefik configuration
are separate steps. Do not trust broad proxy ranges.

## Future IBKR work (OPS-4, not enabled here)

Inventory actual gateway image digest, container configuration, account mode,
client IDs, persistent settings and existing protective exits on Hetzner
without printing credentials. The earlier observed stable image tag is mutable;
pin the verified digest and review vendor configuration and licensing.
Plan a separate gateway resource with a dedicated broker network shared only
with the approved backend; gateway alone needs broker egress. No host
publication of API or VNC ports, no proxy route, no shared Coolify bridge,
no Docker socket, no copied session cache or credentials in source.
Gateway login and app broker access must not occur until explicit authorization,
old session is quiesced and account/order/position reconciliation is complete.
Validate read-only paper connectivity first with a distinct approved account;
do not use real orders as tests. A separate activation PR must define backend
market-data egress and broker allowlisting, tenant credentials and exact
account/mode guards. This PR intentionally contains no executable gateway
service or execution-enabled configuration.

## Controlled cutover (OPS-5, separate approval)

1. Verify CI, independent review, actual Raw network topology, negative direct-IP
   egress tests, private frontend/API/auth, resource peaks and rollback plan.
   Review unresolved release/security PRs. Disable automatic deploy everywhere.
2. Rehearse restore of a fresh archive into an empty offline scratch database
   with --exit-on-error --single-transaction --no-owner --no-privileges.
   Record exit code, checksum, table counts, exact row counts, revision,
   constraints/index validity and trusted model hashes. Do not reuse populated
   scratch or staging volumes. Retain encrypted backups.
3. Agree maintenance window; inventory working orders, positions, protective
   exits, claims, fills and broker/account state. Pause new entries using
   verified controls while maintaining protective exits. Explicitly resolve
   all exposure and open orders with operator approval; do not automatically
   flatten or cancel protection. Stop old writers only after safe handover
   conditions are met. Confirm no old execution worker or gateway session can
   submit. Capture fresh consistent final dump and row-count baseline after
   quiescence, verify checksum at destination. Initial Dec 13 dump is not final.
4. Restore only into verified empty production DB volume with backend stopped.
   Verify restore success and exact baseline, revision and migrations, secret
   preservation and session policy. Take a pre-migration backup; do not run
   destructive schema changes without review. Do not point staging at this DB.
5. Start approved production candidate only after old writers are stopped;
   keep execution disabled and broker disconnected until a separate approved
   activation. Validate authentication, authorization, reconciled holdings,
   audit trails, market data freshness, TLS and frontend routing before DNS.
   Lower DNS TTL in an approved change beforehand, record old records, then
   switch only after validation. Keep Hetzner and backups available.
6. Separate explicit execution approval: prove only one eligible engine,
   verify broker account and protective exits, limits, reconciliation and
   kill switch with mocks/read-only checks. Do not enable execution in this PR.

## Rollback

Before any new writes, stop Contabo candidate and restore original DNS only
with authorization; verify old broker/account state and protective exits before
restarting Hetzner. After new writes or broker activity, do not simply restart
the stale old database: quiesce new writers, reconcile broker state, preserve
new data and perform approved reverse synchronization or forward recovery.
Never run two execution instances. Retain all volumes and backups until an
explicit retirement decision. No automated DNS, deployment or broker actions.

## Validation

Run docker compose --env-file <dummy-env> -f docker-compose.coolify.prod.yml
--profile commission config --quiet (no real secrets in logs).
Run the staging and production contract tests; test startup guard with a
second attached network and no broker credentials in a disposable local stack.
Check runtime interfaces/routes, actual network Internal flag, no published
ports, database and model mounts, and direct-IP egress. A DNS lookup failure
alone does not prove isolation. Record installed Coolify and Compose versions.
