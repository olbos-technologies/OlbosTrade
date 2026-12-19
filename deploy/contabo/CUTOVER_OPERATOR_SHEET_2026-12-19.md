# Cutover operator sheet — Hetzner half, database transfer, rollback (DRAFT)

**Draft for the owner's review. It authorises nothing.** Do not run any step until the owner
has given the separate cutover approval. The Contabo gateway, backend-attachment and DNS steps
(Part C) are **placeholders**: they depend on Codex's items 2–5 and will be filled in from the
merged, reviewed designs. Times are the operator's; record them as you go.

Read with `docs/MIGRATE_HETZNER_TO_CONTABO.md`, `deploy/contabo/CUTOVER_PLAN_2026-12-19.md` and
`deploy/contabo/MIGRATION_WORKPLAN_2026-12-19.md`.

## Three rules that override everything below

1. **Never press the kill switch.** It cancels every open order, **protective stops included**,
   and flattens all positions with market orders (outside market hours they queue for the next
   open). The freeze is **Manual execution mode**, which sends no orders and touches none.
2. **Resting protective stops at IBKR are the safety net.** Nothing in this sheet cancels or
   modifies an order. If any step asks for that, stop.
3. **One gateway session at a time.** Hetzner's gateway uses `primaryoverride`: if it restarts
   it takes the paper session from whoever holds it.

**Stop conditions** (any one: stop, do not continue, tell Claude): a position without a resting
stop; any position, order or stop that differs from the Part A record; a restore exit code other
than 0 or any row-count difference; a second gateway session; the operator cannot approve 2FA in
time; any command output that is not what this sheet says to expect.

Prompts: **H** = `root@Olbos` (Hetzner), **C** = `root@vmi3775898` (Contabo). Never paste a
password, key, token or 2FA code into the chat. Outputs below contain none.

---

## Part A — Hetzner: freeze and record (H)

**A1. Preconditions the day before** (owner): positions and stops checked in the IBKR mobile app
(view only), the daily 06:10 UTC backup arrived off-site, `git rev-parse HEAD` noted.

**A2. Record the state before touching anything.**
```bash
cd /opt/olbostrade
mkdir -p /root/cutover && cd /root/cutover
date -u +%FT%TZ | tee a2-time.txt
git -C /opt/olbostrade rev-parse HEAD | tee a2-commit.txt
docker ps --format '{{.Names}} {{.Status}}' | tee a2-containers.txt
docker exec olbostrade-db psql -U olbosquant -d olbostrade -Atc "select version_num from alembic_version" | tee a2-alembic.txt
docker exec olbostrade-backend python3 -c 'import json,urllib.request as u; print(json.load(u.urlopen("http://127.0.0.1:8000/api/portfolio/open-orders",timeout=15)))' > a2-open-orders.json 2>&1; head -c 600 a2-open-orders.json
```
Screenshot the dashboard positions, open orders and **Stop coverage**. Expected: every position
has a stop. If the open-orders call returns 401, tell Claude; do not look for a key.

**A3. Freeze new entries: Manual mode.** The key is read *inside* the container and never printed.
```bash
docker exec -i olbostrade-backend python3 - <<'PY'
import os, json, urllib.request
def call(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "X-Api-Key": os.environ["SECRET_KEY"]})
    return json.load(urllib.request.urlopen(req, timeout=15))
print("set  ", call("POST", "/api/trade-desk/execution-mode", {"mode": "manual"}))
print("mode ", call("GET",  "/api/trade-desk/execution-mode"))
print("kill ", call("GET",  "/api/trade-desk/kill-switch"))
PY
```
Expected: the `set` reply shows mode `manual` with **`"persistence": "confirmed"`**; `mode` shows `manual`;
kill switch `{'engaged': False}`. If persistence is `unconfirmed`, the freeze is in force but not saved: wait,
re-run the POST until it reads `confirmed`, otherwise a restart would restore the older mode. Do not continue until it does.
What Manual mode does and does not stop is in `deploy/contabo/FREEZE_SAFETY_VERIFICATION_2026-12-19.md`. If the POST is refused (for example it
needs a connected broker), **stop and tell Claude. Do not use the kill switch.** Re-check the
IBKR app: the same stops, nothing cancelled.

**A4. Stop Hetzner's writers, backend first.**
```bash
cd /opt/olbostrade
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod stop frontend backend
docker ps --format '{{.Names}} {{.Status}}'      # db and gateway still up; backend, frontend not
```
Leave `olbostrade-db` running. Do **not** run `docker compose down` here (it can detach the
gateway's network).

**A5. Stop Hetzner's gateway so it cannot hold the session, and make sure nothing restarts it.**
```bash
crontab -l > /root/cutover/crontab.before     # kept for the rollback
crontab -l | sed 's|^\([^#].*ibkr_watchdog\.sh.*\)$|#CUTOVER# \1|' | crontab -
crontab -l | grep ibkr_watchdog                # expect the line to start with #CUTOVER#
docker stop ibkr-gateway
docker update --restart=no ibkr-gateway
docker inspect -f 'running={{.State.Running}} restart={{.HostConfig.RestartPolicy.Name}}' ibkr-gateway
```
Expected: `running=false restart=no`. Resting stops at IBKR are unaffected by this. Re-check them in
the IBKR app (view only).

**A6. Final dump and exact baseline** (database now quiescent).
```bash
cd /root/cutover
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker exec olbostrade-db pg_dump -U olbosquant -Fc olbostrade > olbostrade-cutover-$STAMP.dump
pg_restore -l olbostrade-cutover-$STAMP.dump 2>/dev/null | wc -l   # needs pg_restore on the host; else skip and rely on the restore
sha256sum olbostrade-cutover-$STAMP.dump | tee a6-sha256.txt
ls -l olbostrade-cutover-$STAMP.dump
docker exec olbostrade-db psql -U olbosquant -d olbostrade -Atc "
  select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint
  from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1" > a6-rowcounts-source.txt
wc -l a6-rowcounts-source.txt; docker exec olbostrade-db psql -U olbosquant -d olbostrade -Atc "select version_num from alembic_version" | tee a6-alembic.txt
```
Expected: non-empty dump (about 65 MB at the last rehearsal), about 64 tables, revision matches
A2. Record the file name, size and SHA-256 in the evidence pack.

**A7. Transfer to Contabo** by the existing restricted backup path (the same one `backup_db.sh`
uses), then verify the checksum **on Contabo**:
```bash
scp /root/cutover/olbostrade-cutover-$STAMP.dump olbos-backup:incoming/      # H
```
```bash
cd /home/olbosbackup/incoming 2>/dev/null || cd /root/olbos-migration        # C; use the path the file landed in
sha256sum olbostrade-cutover-*.dump                                            # must equal a6-sha256.txt
```
If the checksum differs, stop.

---

## Part B — Contabo: restore into the empty production database (C)

Preconditions: backend **not running**; database volume `olbostrade_contabo_prod_pgdata` empty
(0 tables); the Coolify app has auto-deploy off. Do **not** click Redeploy on the production app.
```bash
DB=nriucspkld07ozx9bbzqlxk6-db-1
docker inspect -f '{{.State.Running}} {{.Config.Image}}' $DB
docker ps -a --format '{{.Names}}' | grep nriucspkld07ozx9bbzqlxk6      # only the db container
docker exec $DB sh -c 'echo "user=$POSTGRES_USER db=$POSTGRES_DB"'         # names only, not secrets
```
Then, with `U`/`D` set to those names:
```bash
docker exec $DB psql -U "$U" -d "$D" -Atc "select count(*) from information_schema.tables where table_schema='public'"   # expect 0
docker exec -i $DB pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U "$U" -d "$D" < /path/to/olbostrade-cutover-$STAMP.dump
echo "exit=$?"                                                                                         # expect exit=0
```
Verify:
```bash
docker exec $DB psql -U "$U" -d "$D" -Atc "select version_num from alembic_version"                   # equals a6-alembic.txt
docker exec $DB psql -U "$U" -d "$D" -Atc "
  select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint
  from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1" > /root/cutover/c-rowcounts-dest.txt
diff /root/cutover/a6-rowcounts-source.txt /root/cutover/c-rowcounts-dest.txt && echo COUNTS-EQUAL
docker exec $DB psql -U "$U" -d "$D" -Atc "select count(*) from pg_index where not indisvalid"          # expect 0
docker exec $DB psql -U "$U" -d "$D" -Atc "select status from execution_events where kind='mode_change' order by created_at desc limit 1"   # expect manual
```
Copy `a6-rowcounts-source.txt` to Contabo for the diff. Stop if the exit code is not 0, the
revision differs, or `diff` shows anything. **Do not start the backend yet.**

---

## Part C — Contabo gateway, backend attachment, validation, DNS (PLACEHOLDER)

To be written from the merged and independently reviewed outputs of work-plan items 1–5 (G2
allowlist, G3 DNS, G4 manual-start script and bypass checks, backend↔gateway path, read-only
reconciliation). It must include, at minimum:
- the manual-start script and its refusal conditions; creation of `/etc/olbos/gateway-manual-start`;
- 2FA approval by the owner, "Login has completed", and API port listening;
- the read-only reconciliation compared with `a2-open-orders.json` and the IBKR-app record;
- backend start with `EXECUTION_ENABLED=false` and Manual mode verified;
- private validation, then DNS (`trade.olbos.us`, Cloudflare-proxied; record the old records first).

- **Requirement R1** (`FREEZE_SAFETY_VERIFICATION_2026-12-19.md`): the Contabo backend must not cancel, modify or
  place any order before the activation approval. `EXECUTION_ENABLED=false` does not stop cancels, so the orphan
  sweep and the reconciliation canceller must be gated off, with a test.

Until Part C exists, this sheet **stops after Part B**.

---

## Part D — Rollback (H)

**Rollback A — before any Contabo write, broker activity or DNS change** (the dump restore into
an empty production volume is not a write the app depends on; wipe is not needed):
1. Contabo: backend and gateway stopped, volumes preserved. Nothing else to undo.
2. Hetzner: restore automation and start the gateway **first**:
```bash
docker update --restart=unless-stopped ibkr-gateway
crontab /root/cutover/crontab.before
docker start ibkr-gateway
```
3. Owner approves the IBKR 2FA prompt. Wait about 3 minutes, then:
```bash
docker logs ibkr-gateway 2>&1 | grep -i 'login has completed'
cd /opt/olbostrade && docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod start backend frontend
docker exec olbostrade-backend python3 -c 'import json,urllib.request as u; print(json.load(u.urlopen("http://127.0.0.1:8000/health",timeout=8)).get("broker_connected"))'
```
Do not roll back on the first read; the backend can take a couple of minutes to reconnect.
4. Compare positions, open orders and stops with Part A; mode stays **Manual** until the owner
   raises it through the normal workflow.

**Rollback B — after Contabo has written data, connected the broker or DNS has moved:** do **not**
simply restart Hetzner's stale database. Stop Contabo's writers, reconcile broker state, preserve
the new data, and recover forward or reverse-sync with the owner's approval. Never run two
execution instances.

**Timed drill.** The owner may measure Rollback A once (stop-to-healthy time) during the
maintenance window; record it in the evidence pack. Rollback commands must not be run
speculatively while Hetzner is serving.

---

## Evidence pack (fill in; no secrets, account numbers or row contents)

| Item | Value |
|---|---|
| Hetzner commit / Alembic before | |
| Time frozen (A3) / mode Manual confirmed | |
| Stops confirmed in IBKR app before / after A5 (view only) | |
| Dump file, size, SHA-256 (A6), match on Contabo (A7) | |
| Source and destination row-count `diff` empty | |
| Restore exit code, Alembic equal, invalid indexes = 0 | |
| Hetzner gateway `restart=no`, watchdog commented | |
| Part C evidence links (G2, G3, G4, attachment, reconciliation) | |
| Rollback A timing (if drilled) | |
| Owner's cutover approval (separate from trading activation) | |
