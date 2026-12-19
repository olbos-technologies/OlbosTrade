# Migrating the VPS from Hetzner to Contabo

> **STATUS OF THIS DOCUMENT (2026-12-19).** "Phase 0" to "Phase 6" and the first "Rollback"
> section below are the **generic procedure written before the Contabo-specific design**. They
> are **not authoritative for this move** and their commands must not be copied. In
> particular they predate the manual-start gateway posture, requirement R1 (no broker
> writes on Contabo before activation approval) and the Coolify raw-compose deployment.
> The authoritative sequence is `deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md`, with
> `deploy/contabo/MIGRATION_WORKPLAN_2026-12-19.md`, and the "Amended IBKR gateway handover"
> section at the end of this file. **Where any of them disagree, the operator sheet wins.**

> **Read this first.** `deploy/contabo/README.md` (OPS-2) and
> `deploy/contabo/PRODUCTION_MIGRATION.md` (OPS-3, with OPS-4 to OPS-4.6C) are the
> authoritative, stricter plan: Coolify Raw-mode networking checks, a fresh
> restore rehearsal, and separate approvals for cutover and for enabling
> execution. Where they differ from this page, they win. This page is the
> plain-Docker alternative and a general checklist.

Status: **plan, not yet executed.** Written from the repo's deploy files
(`docker-compose.hetzner.yml`, `deploy/hetzner/*`). Nothing here has been run
against either server; every command is for the operator to run and check.
Contabo-specific details (panel, IP assignment, snapshot features) must be
confirmed on their side, not assumed from this document.

The app is **paper-trading only**. The migration must keep it that way and must
never leave two instances able to act on the same broker account.

> **WARNING — the kill switch is not a pause button.** Engaging it (the dashboard
> emergency button, `POST /api/trade-desk/kill-switch`, `/api/risk/kill-switch/engage`)
> **cancels every open order — resting protective stops included — flattens all positions with
> market orders, and pauses the scheduler.** Outside market hours those closing orders
> queue for the next open. It must never be used to freeze the system for a migration. The
> freeze is **Manual execution mode**, which sends no orders and touches none. (An earlier
> version of this runbook said "engage the kill switch"; that was wrong and is corrected here.)

## The one rule that matters

**Never have the old and the new stack running the autopilot / scheduler at the
same time.** Both would connect to the same IBKR paper account and the same
logical database state and could place duplicate orders. The sequence below stops
the old stack *before* the new one is started, and keeps execution in Manual mode
(never the kill switch — see the warning below) until reconciliation is verified.

## What actually has to move

| Item | Where it lives | Notes |
|---|---|---|
| Code | `/opt/olbostrade` (git clone) | `git clone`, no copying |
| Secrets | `backend/.env.prod` | Copy over SSH (`scp`), **never print or paste it**. Keep `BROKER_ENCRYPTION_KEY`, `SECRET_KEY`, `TRUSTED_PROXY_SECRET`, DB password unchanged: rotating `BROKER_ENCRYPTION_KEY` makes every stored user broker credential undecryptable |
| Database | volume `olbosquant_olbosquant_pgdata` (pinned `external: true`) | Move with `pg_dump` / restore, not by copying the volume |
| Archive | volume `olbostrade_archive` | Check contents before deciding whether it needs copying |
| TLS state | volumes `docker_caddy-data`, `docker_caddy-config` (external) | Optional to copy. Fresh issuance is fine if DNS points at the new box; the compose file expects these volumes to exist (see below) |
| ML models | `backend/ml/model_registry/` (not in git, mounted read-only) | Copy the directory |
| IB Gateway | separate container `ibkr-gateway`, volume `ibkr-gateway_ibkr_settings`, network `docker_default` | Recreated with `docker run` from `deploy/hetzner/README.md`; needs IBKR credentials and a 2FA approval |
| Cron / watchdogs | `install_backup_cron.sh`, `install_mem_sampler.sh` (**not** `install_ibkr_watchdog.sh` on Contabo) | Re-run on the new host |
| Backups | `/opt/olbostrade-backups` | Local only today; no off-site copy was configured as of `PAPER_PILOT_READINESS.md`. Fix this as part of the move |
| DNS | `trade.olbos.us` (Caddyfile site) | A/AAAA record to the new IP |

## Phase 0 — Decide and prepare (days before, any time)

Open questions to settle first:

- Contabo plan, region, and whether the plan has enough RAM. The compose file
  sets per-service memory limits; compare with `docker stats` on the current box
  and with the output of the mem sampler.
- Does Hetzner currently run IB Gateway on the same host? (README says yes.) If
  so the gateway moves too, and the **IBKR account's IP allow-listing / login
  location** may need updating. Expect IBKR to treat a new IP as a new login.
- Database size: `docker exec olbostrade-db psql -U olbosquant -d olbostrade -c "select pg_size_pretty(pg_database_size('olbostrade'))"`.
  This sets the downtime for the dump/restore.
- DNS provider and current TTL for `trade.olbos.us`.

Preparation (safe, no impact):

1. **Lower the DNS TTL** to 300 s at least 24 h before cut-over.
2. Provision the Contabo VPS: Ubuntu LTS, non-root sudo user, SSH keys only,
   password login off, `ufw` allowing only 22, 80, 443. Do **not** publish
   4002/4004 or 5432 publicly.
3. Install Docker Engine + compose plugin, `cron`, `git`, `rclone` (if using it
   for off-site backups).
4. `git clone` the repo to `/opt/olbostrade`; `git checkout main`.
5. Create the external resources the compose file expects, **empty**, so
   `docker compose up` does not abort:

   ```bash
   docker network create docker_default
   docker volume create olbosquant_olbosquant_pgdata
   docker volume create docker_caddy-data
   docker volume create docker_caddy-config
   ```

   (If you restore the Caddy volumes from the old box, skip the last two.)
6. Copy `backend/.env.prod` from the old host to the new one with `scp`
   (`chmod 600`). Check with key names and counts only, for example
   `cut -d= -f1 backend/.env.prod | sort | wc -l` on both and compare. Do not
   `cat` it.
7. Copy `backend/ml/model_registry/` across.
8. Do a **dry build** on the new box (`docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod build`)
   without starting it. Do not bring the stack up yet.
9. Take a trial dump and restore it into the new box to measure the time and
   prove the restore works (see Phase 2). Drop it afterwards. This is also the
   first recorded restore drill, which `PAPER_PILOT_READINESS.md` notes is
   missing.

## Phase 1 — Cut-over window

Choose a window **outside US market hours**, after 21:00 UTC on a weekday or on
a weekend, in paper mode. Allow 1–2 hours.

1. On the **old** host: set the execution mode to **Manual** via the API (see
   `deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md`) so nothing new is opened.
   **Never press the kill switch for this**: it cancels every order, protective stops
   included, and flattens positions with market orders. Note open positions and open orders (screenshot
   or export) for later comparison.
2. Stop the application so the database is quiescent. The ordering matters:

   ```bash
   cd /opt/olbostrade
   docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod stop frontend backend
   ```

   Leave `olbostrade-db` running for the dump. Do **not** run `docker compose down`
   on this stack without reading the README note about `docker_default` and
   `ibkr-gateway`.
3. Stop the old IB Gateway too (`docker stop ibkr-gateway`) so the old host
   cannot hold the broker session. Then run `docker update --restart=no ibkr-gateway`:
   Hetzner's gateway uses `EXISTING_SESSION_DETECTED_ACTION=primaryoverride`, so any restart
   (reboot, watchdog, a stray `docker start`) would take the session away from Contabo. Disable the old watchdog cron so it does not
   restart it: `crontab -l`, then comment out the `ibkr_watchdog.sh` line.

## Phase 2 — Database

On the old host:

```bash
docker exec olbostrade-db pg_dump -U olbosquant olbostrade | gzip > /root/olbostrade-migrate.sql.gz
gzip -t /root/olbostrade-migrate.sql.gz
sha256sum /root/olbostrade-migrate.sql.gz
# record the counts you will compare after the restore:
docker exec olbostrade-db psql -U olbosquant -d olbostrade -Atc \
  "select relname, n_live_tup from pg_stat_user_tables order by 1" > /root/rowcounts-old.txt
docker exec olbostrade-db psql -U olbosquant -d olbostrade -Atc "select version_num from alembic_version"
```

Transfer with `scp` (or `rsync`) to the new host and check the sha256 matches.

On the new host, start **only the database**:

```bash
cd /opt/olbostrade
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod up -d olbostrade-db
# wait for healthy, then
gunzip -c olbostrade-migrate.sql.gz | docker exec -i olbostrade-db psql -U olbosquant -d olbostrade -v ON_ERROR_STOP=1
```

Compare the row counts and the `alembic_version` against the old values. The
restore is done only when they match. Because `update.sh` runs `alembic upgrade
head`, the new box must be on the same commit as the old one (`git rev-parse
HEAD` on both) before the first start.

## Phase 3 — Gateway and application (new host)

1. *Legacy, do not follow on Contabo.* This step started the gateway with the Hetzner
   `docker run ... --restart unless-stopped` command. On Contabo the gateway is started only by
   the reviewed manual-start script (work-plan item 3) after the network policy is verified,
   with the owner approving 2FA; nothing may start it automatically.
2. Bring the stack up **in Manual mode with execution disabled** (the mode is persisted
   in the database restored in Phase 2; verify, do not assume):

   *Legacy, do not run on Contabo:* `deploy/hetzner/up.sh` is the Hetzner-style compose start.
   On Contabo the application runs from the Coolify raw-compose resource, and no backend
   may be given broker access until requirement R1 is implemented and tested.

   Caddy will request a certificate only once DNS points at this host, so
   until Phase 4 the HTTPS name will not serve. Use an SSH tunnel to
   `127.0.0.1` for checks meanwhile; do not open plain-HTTP site blocks (a guard
   test forbids it).
3. Verify before touching DNS:
   - `docker compose ... ps` shows backend, frontend, caddy, olbostrade-db healthy.
   - Backend `/health` ok and IBKR connected.
   - Execution mode is **Manual** and `EXECUTION_ENABLED` is false; the kill switch is
     **not** engaged (and must not be).
   - Reconciliation: positions and open orders in the app equal the broker's,
     and equal the list recorded in Phase 1.
   - `alembic current` equals the old head.

## Phase 4 — DNS and TLS

1. Change the `trade.olbos.us` record to the new IP. Because the TTL was
   lowered, propagation takes minutes.
2. Watch Caddy obtain the certificate (`docker logs olbostrade-caddy`). The
   original compose file warns about Let's Encrypt rate limits when volumes are
   recreated; one issuance is fine, repeated failed attempts are not, so make
   sure DNS is correct *before* restarting Caddy repeatedly.
3. Confirm `https://trade.olbos.us` prompts for Basic Auth (both `DASH_USER` and
   `DASH_PASS` set) and that `http://` redirects to `https://`.

## Phase 5 — Ops on the new host

**Contabo is a manual-start gateway host** (`/etc/olbos/gateway-manual-start` exists).
Do **not** install the gateway watchdog there; its installer refuses. Install the backup
cron and the memory sampler only.

```bash
bash deploy/hetzner/install_backup_cron.sh
bash deploy/hetzner/install_mem_sampler.sh
# The gateway watchdog is deliberately NOT installed on Contabo (its installer refuses).
```

- Configure an **off-site** backup target (`BACKUP_RCLONE_REMOTE` or
  `BACKUP_SCP_TARGET` in `backend/.env.prod`) and run `backup_db.sh` once by
  hand; confirm the file arrives off the box.
- Update the runbooks and the deploy docs for the new host path and provider.

## Phase 6 — Re-enable trading, then keep the old box as rollback

1. Only after the checks above pass, and during the next market session
   preparation, raise the execution mode on the **new** host through the normal
   approval workflow.
2. Watch the first scheduled cycle and the first reconciliation.
3. **Keep the Hetzner server, stopped but intact, for at least a week.** Do not
   delete its volumes. Never start its stack while the new one is live.
4. After the retention period and a successful restore drill from an off-site
   backup, destroy the Hetzner server and revoke its SSH keys.

## Rollback

*Legacy generic summary; the authoritative rollback is Part D of the operator sheet.*
Before DNS has moved and before execution is re-enabled:

1. **Stop and verify Contabo first**: stop its backend, then its gateway, and confirm no
   Contabo gateway session or process remains. Never have two gateway sessions.
2. Only then start Hetzner's gateway (its restart policy and watchdog stay suppressed until
   a **fresh** login and a verified broker book), then its backend in Manual mode.
3. Data written on the new box after the cut-over would have to be dumped and brought back;
   this is why trading stays disabled until Phase 6.

## Checks after the move

- `git rev-parse HEAD` is the same on the new host as the commit that was live.
- Execution mode (Manual), paper mode, allocation limits and guardrails status
  read the same as before the move.
- Backend log shows no repeated "Failed to connect to IBKR".
- Cron has the backup and sampler entries (and **no** gateway watchdog on Contabo).
- A restore from the newest backup has been rehearsed into a scratch database.

## Implications

- No code, schema or migration change is required by the move itself.
- Environment variables are the same; only host-specific values (the
  `TRUSTED_IPS` range if the Docker subnet differs, the off-site backup target)
  may change.
- Expect a service outage of roughly the dump + restore + DNS time, plus the
  IBKR re-login. Do it outside market hours.
- References to "Hetzner" in file and script names are cosmetic; renaming them
  is a separate change, because guard tests and `update.sh` refer to them.

---

# Amended IBKR gateway handover — single paper account (owner decision 2026-12-16)

**Status: proposed procedure, nothing here is executed or authorised.** It amends
`deploy/contabo/IBKR_HANDOVER.md` (OPS-4), which asks for a distinct approved paper
account for any earlier test. The owner has **no second paper account** and has
decided to accept a single-account, sequential handover instead. That is a
deviation from OPS-4 and from the OPS-3 cutover steps; Codex's activation PR must be
reviewed against this page, and whichever is stricter wins on any point of conflict.
It does not relax any of: no live orders as tests, no two eligible engines, no
credentials in git, execution disabled until a separate activation approval.

## Why this order is safe enough

- Two gateways logged in to one paper account displace each other, and Hetzner's
  gateway is configured to take over an existing session. So the Contabo gateway
  must never log in while Hetzner's gateway is running.
- Protective stops are GTC orders **held at the broker**. They keep working while
  both gateways and both backends are down, which is what makes a short broker-less
  window tolerable. A position with no resting stop makes the window unsafe, so this
  is a hard precondition, not a nicety.
- Everything except the login itself is tested offline first.

## What is tested before the window, with no IBKR login on Contabo

1. The pinned gateway image digest pulls on Contabo (linux/amd64) and its metadata
   matches OPS-4; record the image ID and manifest digest.
2. The egress policy (deny by default, IBKR destinations only, DNS as needed) is
   installed and tested with **dummy** credentials and no vendor startup: from the
   gateway's network namespace, an allowed destination connects and an arbitrary
   other address, including by direct IP, does not.
3. The dedicated internal broker network, the new settings volume (never the 317 MB
   Hetzner session volume) and the password secret file are created with correct
   ownership and mode; readable by the image user; contents never printed.
4. The backend attaches to the broker network with **execution disabled**, still
   rejects an external default route, and the database startup guard is unchanged.
5. A rollback rehearsal on paper: the exact Hetzner restart commands are written out
   and read through, including who approves 2FA on which phone.
6. The restore rehearsal at the **current** Alembic revision has passed with exact
   row counts (done 2026-12-16 at `0049`; repeat if the revision changes).

## Preconditions on the day

- Weekend, US market closed, with the operator holding the phone that approves IBKR
  two-factor prompts, and enough time to roll back (allow the whole window).
- No open order the operator does not understand; every open position has a
  protective stop **resting at IBKR** (the app's "Stop coverage" shows none missing,
  and the broker's own order list confirms it independently).
- Execution mode set to **Manual** (not the kill switch), so nothing new opens and every
  resting protective stop stays in place. Closing orders stay possible.
- Hetzner's off-site backup copy is current and a restore from it is proven.
- The Hetzner database is backed up now, checksummed, and its exact row counts
  recorded for the final comparison.
- Hetzner's restart automation is understood: the gateway watchdog cron
  (`ibkr_watchdog.sh`) would restart the gateway during the window. Disable it
  first and note the time.
- A stop condition list is agreed (below) and the operator can abort at any step.

## Procedure

1. **Freeze.** Set the execution mode to **Manual** (never engage the kill switch), confirm no working
   entry orders. Record positions, open orders, protective stops and the account
   state, without printing account numbers into notes.
2. **Stop Hetzner's backend, then Hetzner's gateway.** Disable the watchdog cron
   first. Confirm both are stopped and that nothing on Hetzner can still reach the
   broker. From here there is exactly zero or one gateway session, never two.
3. **Take the final database dump** on Hetzner after the backend is stopped, verify
   its checksum, transfer it, and record exact row counts at the source.
4. **Restore into the empty Contabo production database volume** with the backend
   stopped, `--exit-on-error --single-transaction`. Confirm exit code, revision and
   exact counts against step 3. Do not point staging at this database.
5. **Start the Contabo gateway, read-only, paper, human-approved MFA.** Use the
   pinned image and the secret file. The operator approves the 2FA prompt. Verify
   without logging identifiers: the expected account identity, that the API is
   read-only, no API or VNC port is published, and that the session behaves as
   expected. **Do not submit any order to test.**
6. **Read-only reconciliation.** Query positions, open orders and fills through the
   read-only API; compare with the step 1 record. Every position, order and
   protective stop must match. Any difference stops the procedure.
7. **Start the Contabo backend with execution disabled**, attached to the broker
   network. Verify authentication, authorisation, reconciliation, stale-data
   handling and that the app does not mutate broker state. Keep Hetzner's database
   as the authoritative record until step 8 passes.
8. **Validate before DNS:** private access to the frontend, application login, the
   dashboard auth decision applied, TLS, WebSockets, market-data freshness, backups
   scheduled on Contabo. Lower the DNS TTL in an approved change beforehand, record
   the old records, then switch only after validation.
9. **Hold.** Execution stays disabled and the mode stays Manual on Contabo.
   Enabling execution is a **separate activation approval** with its own checks:
   exactly one eligible engine, a gateway able to place and maintain orders
   (read-only mode cannot maintain stops), account and mode guards, and reconciled
   protective exits. Hetzner remains stopped but intact, not deleted.

## Stop conditions (abort and roll back)

Any of: a stop missing at IBKR before the window; a position, order or stop that
does not match after the Contabo login; the account identity not as expected; the
gateway offering a read/write API when read-only was required; a published API or VNC
port; an egress test that reaches an unapproved address; restore exit code non-zero or
counts that differ; a second gateway session appearing; the operator unable to
approve 2FA in time.

## Rollback

Before any write to the Contabo database and before any broker activity on Contabo:

1. Stop the Contabo backend, then the Contabo gateway. Preserve its volumes. **Verify** no
   Contabo gateway container or session remains before touching Hetzner.
2. On Hetzner, start the gateway first, and the operator approves 2FA; confirm the
   session is up and that positions, orders and stops still match the step 1 record.
3. Start the Hetzner backend and confirm health; keep the mode Manual until
   a reconciliation pass is clean, then release it through the normal workflow.
4. Re-enable the watchdog cron.

After any Contabo database write or broker activity, do **not** simply restart the
stale Hetzner database: quiesce the new writers, reconcile broker state, preserve the
new data, and recover forward or reverse-sync with approval. Never run two engines.

## Evidence to record (no secrets)

Image ID and digest; egress test results; restore exit code, checksum and exact
counts; the position, order and stop comparison before and after; timestamps of each
stop and start; who approved each 2FA; the rollback rehearsal. Keep these alongside
`deploy/contabo/REHEARSAL_2026-12-15.md`.

## Open questions for the owner

- The weekend and the length of the window; whether the broker's own weekly paper
  restart falls inside it.
- Whether the dashboard Basic Auth layer is added before DNS moves.
- Whether Codex's activation PR already assumes a second account anywhere else.
