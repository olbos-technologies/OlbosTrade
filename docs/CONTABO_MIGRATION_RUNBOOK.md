# Contabo migration — paper pilot

Milestone: **R0 operational confidence**. This is a migration plan, not a
record of a completed cutover or approval to resume trading. Record UTC times,
the deployed commit, and redacted evidence in a private operations log. Follow
`docs/PAPER_PILOT_READINESS.md` for the separate paper-pilot decision.

## Inventory verified 2026-12-12

| Item | Observation | Consequence |
| --- | --- | --- |
| Candidate host | `144.126.155.198`, Ubuntu 24.04, Docker and Compose installed | SSH key access worked as `root`; host identity still needs operator confirmation. |
| Capacity at inspection | 11,960 MiB RAM, 60 GiB free on a 193 GiB root filesystem | Measure the source database, backup, images, model files, and peak memory before copying. This is a shared host. |
| Existing workload | Coolify and several application/database containers running | Do not prune daemon-wide images, volumes, or networks. |
| Ingress | Coolify's Traefik owns public 80/443 and 8080 | `docker-compose.hetzner.yml` cannot run unchanged: its Caddy service binds 80/443 and its frontend binds localhost 8080. |
| OlbosTrade stack | No `olbostrade-*` containers observed on this host | Nothing has been migrated or deployed here by this runbook. |
| Source host | Not yet identified or inspected | Current production commit, database size, backup validity, gateway state, and cron jobs remain unknown. |

The source compose file also requires external Docker volume names
`olbosquant_olbosquant_pgdata`, `docker_caddy-data`, `docker_caddy-config`, and
external network `docker_default`. The separate `ibkr-gateway` must be on the
network that resolves `IBKR_HOST`. Its Caddy configuration routes all requests
through frontend nginx so that Basic Auth also covers `/api` and `/ws`.
Do not publish the backend directly or bypass frontend authentication.

## Decisions before a deployment change

1. Confirm that this is the intended Contabo host and identify the source
   Hetzner SSH host. Record current source SHA, Docker Compose configuration,
   database size, mounted model files, container state, gateway configuration,
   backup and watchdog crontabs, and a broker-side paper account snapshot.
   Read secrets only on the hosts; do not put them in Git, chat, or logs.
2. Choose ingress on the shared host. Prefer an isolated OlbosTrade Compose
   project with a private database and frontend attached to Coolify's proxy
   network, with an explicitly configured authenticated route for
   `trade.olbos.us`. Stage first on a separate hostname or loopback-only
   port. Do not start the existing Caddy or reuse port 8080.
3. Estimate required disk as at least the uncompressed database plus one
   compressed backup, Docker images/build cache, model files, logs, and
   rollback reserve. Check memory and swap under a build and broker reconnect;
   the current backend limit alone is 3000 MiB. If the shared host lacks
   headroom, use a dedicated Contabo VPS/VDS instead.
4. Select one source of truth for broker execution. Never allow old and new
   application workers to submit orders to the same paper account
   concurrently. Keep the candidate deployment disconnected from the
   IBKR Gateway and with execution disabled until reconciliation and cutover.

## Migration sequence

### 1. Source baseline and recoverable backup

- Record source commit/image digest, Alembic revision, application and broker
  mode, kill-switch state, open orders, positions, cash, execution claims,
  ambiguous submissions, and account-value timestamp. Unknown is not zero.
- Run `deploy/hetzner/backup_db.sh` on the source host. It writes a compressed
  plain SQL dump and checks gzip integrity. Verify its exit code, file size,
  SHA-256, and retrieval from an off-site location. Treat a failed transfer
  or untested dump as a stop condition.
- Restore a **copy** into a disposable, isolated PostgreSQL 16 database first.
  Compare the Alembic revision, table counts, selected redacted records, and
  backup timestamp. Do not point a running worker at the drill database.
- Copy `backend/.env.prod` over an encrypted channel with owner-only
  permissions, preserving auth, broker encryption, and proxy secrets. Copy
  untracked `backend/ml/model_registry` contents if the deployed application
  uses them. Inventory any other bind mounts and host cron dependencies.

### 2. Candidate stack, with no order path

- Create a provider-specific Compose configuration for the shared host and
  review its resolved `docker compose config` before starting anything. It
  must use distinct container, volume, and network names; no Caddy; no public
  database/backend port; and no frontend bind on 8080. Keep the frontend
  nginx layer on the request path. Do not reuse the Hetzner external volume
  names merely to make Compose start.
- Restore the validated dump into a **new, empty** PostgreSQL 16 target volume.
  Check the target identifier before restore. Do not run migrations until the
  restored revision is known and the target checkout is deliberately chosen.
  Then migrate with the new backend image while it is not serving requests.
- Start the candidate frontend and backend without access to a trading
  gateway. Verify that missing broker data is visibly unavailable, that
  authentication works, and that API calls cannot submit orders. Verify the
  exact commit, schema head, health, logs, time sync, and mobile/desktop flows.
  A health `200` alone is insufficient.
- Configure and test daily backup, off-site receipt, isolated restore, and
  the gateway watchdog on the new host. Host cron entries are not inside
  Docker Compose and will not migrate automatically.

### 3. One-writer cutover

- Announce a maintenance window. Stop or disable the old execution worker,
  confirm no in-flight or ambiguous broker submission, and record a final
  broker-side paper snapshot. If any order outcome is unknown, stop and
  reconcile it before changing writer ownership.
- Take and verify a final source dump; restore it on the candidate and
  repeat schema and record checks. Compare broker orders, fills, positions,
  cash, and account identity with application state. Document any discrepancy.
- Attach exactly one paper IBKR Gateway to the new backend network and verify
  session/account identity and paper mode. Verify kill switch and authorized
  risk-reducing exits before deliberately re-enabling execution. A DNS change
  is not an execution lock and does not prove single-writer ownership.
- Route the domain through the existing Coolify proxy and verify TLS, Basic
  Auth/application auth, API and WebSocket routing, browser flows, and
  externally observed status. Change DNS only after the route and rollback
  are ready. Record DNS TTL and old/new address observations.

### 4. Rollback and post-cutover checks

- Retain the old host, its database and a validated backup until a defined
  observation period passes. Do not run old and new workers concurrently.
- To roll back, first disable new execution and reconcile broker state;
  only then restore old ingress and deliberately choose the old worker as the
  single writer. A stale database cannot simply resume trading after orders
  or fills happened elsewhere. Restore or replay broker events as required.
- Check memory, disk, DB backup success, broker reconnects, stale account
  snapshots, reconciliation sweep, order/position differences, auth failures,
  and application logs during the window. Record who performed and reviewed
  each gate. Keep automation off if a required gate is unverified.

## Current state

Only a read-only Contabo inventory has been performed. **No data copied,
containers started, DNS changed, gateway attached, or trades placed.** The
source host, source backup and exact Coolify route must be inspected before
implementation and cutover can proceed.
