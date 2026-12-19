# Cutover operator sheet — Hetzner half, database transfer, rollback (DRAFT v2)

**Draft for the owner's review. It authorises nothing.** Do not run any step until the owner has
given the separate cutover approval. Revised after Codex's independent review of v1.

The Contabo gateway, backend-attachment and DNS steps (Part C) are **placeholders**, and they
carry a hard precondition: **requirement R1** (`R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md`)
must be implemented, tested and independently reviewed **before any Contabo backend is given
broker access**. Until then this sheet stops after Part B.

Read with `deploy/contabo/CUTOVER_PLAN_2026-12-19.md`, `deploy/contabo/MIGRATION_WORKPLAN_2026-12-19.md`
and `deploy/contabo/FREEZE_SAFETY_VERIFICATION_2026-12-19.md`. The generic phases in
`docs/MIGRATE_HETZNER_TO_CONTABO.md` are legacy; **this sheet wins** where they differ.

## Rules that override everything below

1. **Never press the kill switch.** It cancels every open order, **protective stops included**,
   and flattens all positions with market orders (outside market hours they queue for the open).
2. **Manual mode is a soft freeze, not a quiescence barrier.** It stops *new automated* entries
   at the dispatch step. It does not stop an entry that already passed that step, it does not
   block the dashboard's approval and manual-trade routes, and it does not stop the scheduler's
   order cancellers. The barrier is what comes after it: the frontend stopped, the backend
   stopped, the claims table clean, and a fresh broker-side snapshot that matches the baseline.
3. **Resting protective stops at IBKR are the safety net. Nothing in this sheet cancels,
   modifies or places an order.** If anything is in flight, unknown or different, it is a
   **hard stop**: do not try to cancel or "fix" it; tell Claude.
4. **One gateway session at a time.** Hetzner's gateway uses `primaryoverride`: a restart takes
   the paper session from whoever holds it.
5. **No raw account records in chat or notes.** Never print `orders`, order ids, account ids,
   screenshots with account numbers, or any key. Share counts, tickers, quantities and pass/fail.

**Stop conditions** (any one: stop, do not continue, tell Claude): a position without a resting stop;
a difference between any snapshot and the baseline; a working entry order, an in-flight entry or a
claim in `submitted`/`unknown`; a command with a non-zero exit status; a restore exit code other than 0
or any row-count difference; a second gateway session; the operator cannot approve 2FA in time; any
output that is not what this sheet says to expect.

Prompts: **H** = `root@Olbos` (Hetzner), **C** = `root@vmi3775898` (Contabo).

### The four broker-side snapshots (owner, IBKR mobile app or portal, view only)

Record, **by hand and without account numbers**, for every position: ticker, quantity, and whether a
resting stop exists; plus the count of any other open orders. Take it at **S0** (baseline, before the
freeze), **S1** (after the freeze and the frontend stop), **S2** (after the backend stop, gateway still
up) and **S3** (after the gateway stop). Each must equal S0. Any difference, unknown or in-flight order
is a hard stop.

---

## Part A — Hetzner: freeze, quiesce, record (H)

Run the scripts as files (`bash script.sh`), never pasted into an interactive shell with `set -e`.

**A1. Preconditions (the day before, owner):** S0 taken; the 06:10 UTC backup arrived off-site;
`git -C /opt/olbostrade rev-parse HEAD` noted; no one else logged into the dashboard or IBKR.

**A2. Redacted record before touching anything.**
```bash
umask 077; install -d -m 700 /root/cutover; cd /root/cutover
{ date -u +%FT%TZ; git -C /opt/olbostrade rev-parse HEAD; } | tee a2-time-commit.txt
docker ps --format '{{.Names}} {{.Status}}' | tee a2-containers.txt
docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' ibkr-gateway | tee prior-restart-policy.txt
crontab -l > crontab.before
docker exec -i olbostrade-backend python3 - <<'PY' | tee a2-orders-summary.txt
import os, json, urllib.request
req = urllib.request.Request("http://127.0.0.1:8000/api/portfolio/open-orders",
                             headers={"X-Api-Key": os.environ["SECRET_KEY"]})
d = json.load(urllib.request.urlopen(req, timeout=15))
print({k: d.get(k) for k in ("available", "source", "unprotected_is_reliable", "order_count",
                              "protective_order_count", "open_position_count")})
print("protected_tickers:", d.get("protected_tickers"))
print("positions_without_stop:", [(x.get("ticker"), x.get("quantity")) for x in d.get("positions_without_stop", [])])
PY
```
This prints a **whitelisted summary only**; the raw `orders` list (which carries order and account
identifiers) is never printed or saved. Expected: `source` `refreshed`, `unprotected_is_reliable` `True`,
`order_count` equal to `protective_order_count`, `positions_without_stop` empty. If the call returns
401, do not look for a key: rely on S0 and the dashboard's Stop coverage panel (redact before saving).

**A3. Soft freeze: Manual mode, with confirmed persistence.** The key is read inside the container.
```bash
docker exec -i olbostrade-backend python3 - <<'PY'
import os, json, urllib.request
def call(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "X-Api-Key": os.environ["SECRET_KEY"]})
    return json.load(urllib.request.urlopen(req, timeout=15))
r = call("POST", "/api/trade-desk/execution-mode", {"mode": "manual"})
print("set  ", {k: r.get(k) for k in ("mode", "persistence")})
print("mode ", call("GET",  "/api/trade-desk/execution-mode").get("mode"))
print("kill ", call("GET",  "/api/trade-desk/kill-switch"))
print("pending approvals:", call("GET", "/api/trade-desk/pending").get("count"))
PY
```
Expected: `mode: manual` with **`persistence: confirmed`**; kill switch `{'engaged': False}`. If persistence is
`unconfirmed`, repeat until `confirmed`; do not continue before. If the POST is refused, **stop; do not
use the kill switch.** From now on **nobody** uses the dashboard, approvals, manual trade or TWS.
Record the pending-approvals count; do not approve or reject any.

**A3b. Block operator order actions, then wait for quiescence.**
```bash
cd /opt/olbostrade
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod stop frontend
docker ps --format '{{.Names}} {{.Status}}'          # frontend gone; backend, db, gateway still up
```
Stopping the frontend removes the dashboard's order routes. Then, twice, a minute apart, confirm nothing is
in flight (both reads must be clean):
```bash
for i in 1 2; do
  docker exec olbostrade-db psql -U olbosquant -d olbostrade -v ON_ERROR_STOP=1 -Atc \
    "select status, count(*) from position_claims where status in ('submitted','unknown') group by 1"
  sleep 60
done
```
Expected: **no rows**, both times. Then re-run the A2 summary: `order_count` still equals `protective_order_count`
(only protective orders rest). A working entry or an unresolved claim is a **hard stop** — do not cancel it.

**A4. Stop the backend; confirm; snapshot S1.**
```bash
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod stop backend
docker ps --format '{{.Names}} {{.Status}}'          # db and gateway up; backend, frontend gone
docker exec olbostrade-db psql -U olbosquant -d olbostrade -v ON_ERROR_STOP=1 -Atc \
  "select count(*) from position_claims where status in ('submitted','unknown')"      # expect 0
```
Owner takes **S1**; compare with S0.

**A5. Stop Hetzner's gateway in the order that cannot race the watchdog.** Take the three actions in
this order; do not stop the container first.
```bash
cd /root/cutover
docker update --restart=no ibkr-gateway                          # 1. nothing can restart it
docker inspect -f 'restart={{.HostConfig.RestartPolicy.Name}}' ibkr-gateway    # expect restart=no
crontab -l | sed 's|^\([^#].*ibkr_watchdog\.sh.*\)$|#CUTOVER# \1|' | crontab -   # 2. disable the watchdog cron
crontab -l | grep ibkr_watchdog                                  #    expect the line to start with #CUTOVER#
pgrep -af ibkr_watchdog || echo "no watchdog process"            # 3. no in-flight run
```
If a watchdog process is listed, wait until it exits and repeat the `pgrep`; do not stop the gateway while one
runs. Then:
```bash
docker stop ibkr-gateway
docker inspect -f 'running={{.State.Running}} restart={{.HostConfig.RestartPolicy.Name}}' ibkr-gateway   # running=false restart=no
systemctl list-timers --all 2>/dev/null | grep -i -E 'ibkr|gateway' || echo "no gateway timer"
```
Owner takes **S3** (stops rest at IBKR server-side and are unaffected). Before any session transfer, confirm
**both hosts are isolated**: on H the gateway is stopped as above; on **C**:
`docker ps -a --format '{{.Names}} {{.Status}}' | grep -i -E 'gateway|backend' || echo none-running`.
Optionally take S2 between A4 and A5 (gateway still up).

**A6. Final dump and exact baseline — fail-closed.** Save as `a6-dump.sh` and run `bash a6-dump.sh`:
```bash
set -euo pipefail
umask 077
cd /root/cutover
STAMP=$(date -u +%Y%m%dT%H%M%SZ); echo "STAMP=$STAMP" > stamp.env
DUMP="olbostrade-cutover-$STAMP.dump"
docker exec olbostrade-db pg_dump -U olbosquant -Fc olbostrade > "$DUMP.partial"
mv "$DUMP.partial" "$DUMP"                       # only a pg_dump that exited 0 gets its real name
test -s "$DUMP"
docker exec -i olbostrade-db pg_restore -l < "$DUMP" > "$DUMP.toc"
test "$(wc -l < "$DUMP.toc")" -gt 100
q() { docker exec olbostrade-db psql -U olbosquant -d olbostrade -v ON_ERROR_STOP=1 -Atc "$1"; }
q "select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint
   from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1" > rowcounts-source.txt
test -s rowcounts-source.txt
q "select version_num from alembic_version" > alembic-source.txt;  test -s alembic-source.txt
q "select pg_database_size('olbostrade')" > dbsize-source.txt;      test -s dbsize-source.txt
sha256sum "$DUMP" > "$DUMP.sha256"
sha256sum "$DUMP" "$DUMP.toc" rowcounts-source.txt alembic-source.txt dbsize-source.txt stamp.env > MANIFEST.sha256
echo "dump=$DUMP size=$(stat -c %s "$DUMP") toc_lines=$(wc -l < "$DUMP.toc") tables=$(wc -l < rowcounts-source.txt) alembic=$(cat alembic-source.txt)"
```
Expected: it prints one summary line (about 64 tables, 65 MB at the last rehearsal) and exits 0. A non-zero exit
or a missing file means **stop**; delete nothing, tell Claude.

**A7. Transfer the exact files, then verify on Contabo.** On H (exact names, no wildcard):
```bash
cd /root/cutover && . ./stamp.env && DUMP="olbostrade-cutover-$STAMP.dump"
scp "$DUMP" "$DUMP.sha256" "$DUMP.toc" rowcounts-source.txt alembic-source.txt dbsize-source.txt stamp.env MANIFEST.sha256 olbos-backup:incoming/
```
Then on **C**, in the directory where the files landed (`ls -l` to confirm all eight are there):
```bash
set -euo pipefail; umask 077
cd "$(dirname "$(ls -1t /home/olbosbackup/incoming/stamp.env 2>/dev/null || ls -1t /root/olbos-migration/stamp.env)")"
. ./stamp.env; DUMP="olbostrade-cutover-$STAMP.dump"
sha256sum -c "$DUMP.sha256" && sha256sum -c MANIFEST.sha256
```
Both must print `OK` for every line. Any other output is a stop.

---

## Part B — Contabo: restore into the empty production database (C)

Preconditions: no backend running; the Coolify app has auto-deploy off; **do not click Redeploy**. Save
as `b-restore.sh` in the directory from A7 and run `bash b-restore.sh` (it exits on the first failure):
```bash
set -euo pipefail; umask 077
. ./stamp.env; DUMP="olbostrade-cutover-$STAMP.dump"
DB=nriucspkld07ozx9bbzqlxk6-db-1
# -- assert this is exactly the intended database, volume, network and image
test "$(docker inspect -f '{{.State.Running}}' $DB)" = true
docker inspect -f '{{.Config.Image}}' $DB | grep -q '@sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585'
test "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' $DB)" = olbostrade_contabo_prod_pgdata
test "$(docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' $DB)" = "nriucspkld07ozx9bbzqlxk6_isolated "
test "$(docker network inspect nriucspkld07ozx9bbzqlxk6_isolated -f '{{.Internal}}')" = true
test "$(docker inspect -f '{{json .HostConfig.PortBindings}}' $DB)" = null -o "$(docker inspect -f '{{json .HostConfig.PortBindings}}' $DB)" = '{}'
test -z "$(docker ps --format '{{.Names}}' | grep nriucspkld07ozx9bbzqlxk6 | grep -v -- '-db-1' || true)"
U=$(docker exec $DB printenv POSTGRES_USER); D=$(docker exec $DB printenv POSTGRES_DB)    # names, not secrets
p() { docker exec $DB psql -U "$U" -d "$D" -v ON_ERROR_STOP=1 -Atc "$1"; }
test "$(p "select count(*) from information_schema.tables where table_schema='public'")" = 0   # empty right now
# -- restore
docker exec -i $DB pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U "$U" -d "$D" < "$DUMP"
# -- verify
test "$(p "select version_num from alembic_version")" = "$(cat alembic-source.txt)"
p "select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint
   from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1" > rowcounts-dest.txt
diff rowcounts-source.txt rowcounts-dest.txt
test "$(p "select count(*) from pg_index where not indisvalid")" = 0
test "$(p "select status from execution_events where kind='mode_change' order by created_at desc limit 1")" = manual
echo "RESTORE VERIFIED: exit 0, alembic equal, counts equal, 0 invalid indexes, latest mode manual"
```
Expected last line: `RESTORE VERIFIED …`. Anything else is a stop. **Do not start the backend.**

---

## Part C — Contabo gateway, backend attachment, validation, DNS (PLACEHOLDER)

**P0 precondition:** R1 is merged, tested (recording fake broker, every mutating method, every caller) and
independently reviewed before any Contabo backend can reach a broker. Then, from the reviewed, merged outputs of
work-plan items 1–5: the manual-start script and its refusal conditions and `/etc/olbos/gateway-manual-start`;
2FA by the owner, "Login has completed", API port listening; the read-only reconciliation compared with S0;
backend start with `EXECUTION_ENABLED=false`, Manual mode verified, and zero broker writes; private validation, then
DNS (`trade.olbos.us`, Cloudflare-proxied; record the old records first). Until it exists, **stop after Part B.**

---

## Part D — Rollback (H and C)

**Rollback A — before any Contabo broker activity or DNS change.** Hetzner's restart policy and cron stay
**suppressed** until step 5.
1. **Contabo first.** Stop the Contabo backend, then its gateway, preserving volumes. Verify:
   `docker ps -a --format '{{.Names}} {{.Status}}' | grep -i -E 'gateway|backend' || echo none-running` on **C**.
   Do not touch Hetzner before this prints `none-running` (or only exited containers).
2. **Start Hetzner's gateway only** (restart policy still `no`) and note the time:
```bash
cd /root/cutover; T=$(date -u +%FT%TZ); echo "$T" > rollback-start.txt
docker start ibkr-gateway
```
3. Owner approves the IBKR 2FA prompt. After about 3 minutes **assert a fresh login and an open API listener**:
```bash
set -e; T=$(cat /root/cutover/rollback-start.txt)
docker logs --since "$T" ibkr-gateway 2>&1 | grep -q 'Login has completed'
docker exec ibkr-gateway sh -c "grep -qi ':0FA2 .* 0A ' /proc/net/tcp /proc/net/tcp6"
echo "FRESH LOGIN AND LISTENER OK"
```
Anything else: do not start the backend; tell Claude. Do not search the historical log for an older success.
4. Owner verifies the broker book in the IBKR app equals **S0**, and that no second session exists.
5. Start the backend (mode stays **Manual**), then the frontend, and assert it is healthy and connected:
```bash
cd /opt/olbostrade
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod start backend frontend
sleep 120
docker exec olbostrade-backend python3 -c 'import json,urllib.request as u; d=json.load(u.urlopen("http://127.0.0.1:8000/health",timeout=8)); assert d.get("broker_connected") is True, d; print("healthy, broker_connected")'
```
   Wait one reconciliation interval (about 5 minutes) and confirm the dashboard's positions, orders and Stop
   coverage still equal S0.
6. **Only now** restore the recorded automation, deliberately:
```bash
docker update --restart="$(cat /root/cutover/prior-restart-policy.txt)" ibkr-gateway
crontab /root/cutover/crontab.before
docker inspect -f 'restart={{.HostConfig.RestartPolicy.Name}}' ibkr-gateway; crontab -l | grep ibkr_watchdog
```
   The mode stays Manual until the owner raises it through the normal workflow.

**Rollback B — after Contabo has written data, connected a broker or DNS has moved:** do **not** restart Hetzner's
stale database. Stop Contabo's writers, reconcile broker state, preserve the new data, and recover forward or
reverse-sync with the owner's approval. Never run two execution instances.

**Timed drill.** The owner may measure Rollback A once (stop-to-healthy time) in the window; do not run rollback
commands speculatively while Hetzner is serving.

---

## Evidence pack (no secrets, account numbers or row contents)

| Item | Value |
|---|---|
| Hetzner commit / Alembic before; time of freeze | |
| Mode `manual` and `persistence: confirmed` (A3); pending-approvals count | |
| Claims clean twice and after backend stop; order_count = protective_order_count | |
| Snapshots S0, S1, S2 (optional), S3 equal (owner) | |
| Prior restart policy captured; `restart=no` before stop; no watchdog process; cron `#CUTOVER#` | |
| Dump name, size, toc lines, table count; `MANIFEST.sha256` and `sha256sum -c` OK on Contabo | |
| `RESTORE VERIFIED …` line; `diff` empty; latest mode `manual` | |
| Contabo isolation check before session transfer | |
| Part C evidence links (R1, G2, G3, G4, attachment, reconciliation) | |
| Rollback A timing, and the fresh-login assertion output (if drilled) | |
| Owner's cutover approval (separate from trading activation) | |
