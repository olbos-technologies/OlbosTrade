# Migrating the VPS from Hetzner to Contabo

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

## The one rule that matters

**Never have the old and the new stack running the autopilot / scheduler at the
same time.** Both would connect to the same IBKR paper account and the same
logical database state and could place duplicate orders. The sequence below stops
the old stack *before* the new one is started, and keeps the kill switch
engaged until reconciliation is verified.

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
| Cron / watchdogs | `install_backup_cron.sh`, `install_ibkr_watchdog.sh`, `install_mem_sampler.sh` | Re-run on the new host |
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

1. On the **old** host: engage the kill switch / stop autopilot via the UI or
   API so nothing new is opened. Note open positions and open orders (screenshot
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
   cannot hold the broker session. Disable the old watchdog cron so it does not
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

1. Start the gateway using the command from `deploy/hetzner/README.md`
   ("Start the gateway"), with `TRADING_MODE=paper`. Credentials come from the
   operator, typed on the host, not from this repo. Approve 2FA on the IBKR app
   and confirm `docker logs ibkr-gateway --tail 30` shows "Login has
   completed". If login is refused, the cause is likely IBKR's new-location
   check; resolve in the IBKR account, not by changing the app.
2. Bring the stack up **with the kill switch still engaged** (it is persisted
   in the database restored in Phase 2; verify, do not assume):

   ```bash
   bash deploy/hetzner/up.sh       # first start, builds images
   ```

   Caddy will request a certificate only once DNS points at this host, so
   until Phase 4 the HTTPS name will not serve. Use an SSH tunnel to
   `127.0.0.1` for checks meanwhile; do not open plain-HTTP site blocks (a guard
   test forbids it).
3. Verify before touching DNS:
   - `docker compose ... ps` shows backend, frontend, caddy, olbostrade-db healthy.
   - Backend `/health` ok and IBKR connected.
   - **Kill switch is still engaged**, execution mode is paper.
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

```bash
bash deploy/hetzner/install_backup_cron.sh
bash deploy/hetzner/install_ibkr_watchdog.sh
bash deploy/hetzner/install_mem_sampler.sh
```

- Configure an **off-site** backup target (`BACKUP_RCLONE_REMOTE` or
  `BACKUP_SCP_TARGET` in `backend/.env.prod`) and run `backup_db.sh` once by
  hand; confirm the file arrives off the box.
- Update the runbooks and the deploy docs for the new host path and provider.

## Phase 6 — Re-enable trading, then keep the old box as rollback

1. Only after the checks above pass, and during the next market session
   preparation, disengage the kill switch on the **new** host through the normal
   approval workflow.
2. Watch the first scheduled cycle and the first reconciliation.
3. **Keep the Hetzner server, stopped but intact, for at least a week.** Do not
   delete its volumes. Never start its stack while the new one is live.
4. After the retention period and a successful restore drill from an off-site
   backup, destroy the Hetzner server and revoke its SSH keys.

## Rollback

Before DNS has moved and before the kill switch is released: restart the old
`backend`, `frontend` and `ibkr-gateway` on Hetzner, re-enable its watchdog
cron, and shut down the new stack. Data written on the new box after the
cut-over would have to be dumped and brought back; this is why trading stays
disabled until Phase 6.

## Checks after the move

- `git rev-parse HEAD` is the same on the new host as the commit that was live.
- Kill switch, execution mode (paper), allocation limits and guardrails status
  read the same as before the move.
- Backend log shows no repeated "Failed to connect to IBKR".
- Cron has the backup, watchdog and sampler entries.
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
