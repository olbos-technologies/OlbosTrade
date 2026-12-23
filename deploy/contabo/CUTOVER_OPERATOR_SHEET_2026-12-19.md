# Cutover operator sheet — Hetzner half, database transfer, Contabo gateway attachment, rollback (DRAFT v4)

**Draft for the owner's review. It authorises nothing.** Do not run any step until the owner has
given the separate cutover approval. Revised after Codex's independent reviews; v4 (2026-12-20) writes Part C from the merged
designs and records the deployment target.

**Deployment target (owner decision, 2026-12-20):** the **existing Contabo VPS** (`vmi3775898`), shared with Coolify and other applications. No
other server is bought and the other applications are left untouched. The owner has accepted the existing Coolify management plane as
trusted infrastructure; the incident noted earlier was, per the owner, the owner's own agent and VPN (the owner's statement; it has not been
checked by this repository). Evidence gathered for any earlier or other host does not apply to this one.

Part C (Contabo gateway, backend attachment, DNS) is now specified below, but **every tool it uses ships disabled** and several evidence
items are still missing (see "Status of Part C"). **Requirement R1** (`R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md`) is merged and tested, and it
stays a hard precondition: it must hold **before any Contabo backend is given broker access** (broker writes off, marker present). Do not
start Part C until the owner has given the separate cutover approval; this sheet authorises nothing.

Read with `deploy/contabo/CUTOVER_PLAN_2026-12-19.md`, `deploy/contabo/MIGRATION_WORKPLAN_2026-12-19.md` and
`deploy/contabo/FREEZE_SAFETY_VERIFICATION_2026-12-19.md`. The generic phases in
`docs/MIGRATE_HETZNER_TO_CONTABO.md` are legacy; **this sheet wins** where they differ.

## Rules that override everything below

1. **Never press the kill switch.** It cancels every open order, **protective stops included**, and flattens all
   positions with market orders (outside market hours they queue for the open).
2. **Manual mode is a soft freeze, not a quiescence barrier.** It stops new *automated* entries at the dispatch
   step only. It does not stop an entry already past that step, does not block the approval, manual-trade and
   rotation routes, and does not stop the scheduler's order cancellers. The barrier is what follows it: verified
   exclusion of every API caller, the frontend (and proxy) stopped, then the backend stopped, a clean claims
   table, and four matching broker-side snapshots.
3. **Resting protective stops at IBKR are the safety net. Nothing here cancels, modifies or places an order.** Anything
   in flight, unknown or different is a **hard stop**: do not try to cancel or "fix" it; tell Claude.
4. **One gateway session at a time.** Hetzner's gateway uses `primaryoverride`: a restart takes the paper session from
   whoever holds it.
5. **No raw account records in chat or notes.** Never print or paste order ids, account ids, raw broker or health
   payloads, keys, or screenshots showing account numbers. Counts, tickers, quantities and pass/fail only.
6. **Every block below is a script file** (`bash name.sh`) that starts `set -euo pipefail`, asserts its own results and
   exits non-zero on any doubt. Never paste a block into an interactive shell, and never treat an empty filtered
   listing as success without the script confirming the command that produced it succeeded.

**Protective-stop attestation limits (record before relying on it).** `protection.status = attested_protected` from
`POST /api/risk/reconciliation/authoritative` is a point-in-time statement resting on a person's inspection of the two properties the
broker read cannot show (transmitted, no activation window). It is **not** a cutover go, and neither is CI. It does not hold through a
restart, a DAY order's expiry, or a market closure; a fingerprint match cannot detect later changes to those two properties, so inspect
afresh at each handover step; `attested_by` is typed text, not authentication. **OCA partial fills:** IBKR documents that an OCA group can
cancel its other orders even when one member is only partially filled, so a full-size type-1 group does not guarantee a surviving stop. The
tool does not refuse unrelated opening-side or orphan orders (see `cutover_observations`); the final gate must independently refuse
outstanding exposure-increasing or orphan orders and any ambiguous multi-order OCA group unless continuous protection through the
handover is shown, and **no cancellation or modification is authorised to achieve that**. Cross-session order visibility and perm-id
continuity are unproven and block, as do the owner's separate approvals.

**Stop conditions** (any one: stop, do not continue, tell Claude): a position without a resting stop; a difference
between any two snapshots; a working entry order, an in-flight entry or a claim in `submitted`/`unknown`; any non-zero
exit status; an unexpected API caller, container, published port or automation; a restore or manifest check that
is not clean; a second gateway session; the operator cannot approve 2FA in time; output that is not what this sheet
says to expect.

Prompts: **H** = `root@Olbos` (Hetzner), **C** = `root@vmi3775898` (Contabo).

## Decisions that must be explicit before the owner approves the cutover

Record each in the evidence pack; none is implied by this sheet.
1. **Server trust.** Recorded 2026-12-20: the owner accepts the **existing** Contabo VPS and its Coolify management plane as trusted
   infrastructure, and states the earlier incident was the owner's own agent and VPN. Both are the owner's statements, to be written into the
   evidence pack with their scope (a container boundary does not protect against host root or Coolify; the exact-identity management
   exception in Part C binds only the reviewed peers). The G4 audit still refuses every unreviewed peer.
2. **Credentials on the Contabo host.** The host holds other applications' secrets and a plaintext Coolify `APP_KEY`.
   State which have been rotated and which are accepted as-is for now. This sheet rotates nothing.
3. **R1 merged and reviewed** (P0): merged and tested. Part C is written from the merged designs below.
4. **Preflight (below) completed and clean.**

## The four broker-side snapshots (all mandatory)

| Snapshot | Taken | By |
|---|---|---|
| **S0** | **immediately before A3**, the same hour (a day-before baseline is stale) | script A2 (orders) + owner (positions, from the IBKR app) |
| **S1** | after the frontend and proxy are stopped and API exclusion is verified (A3b) | script A2 + owner |
| **S2** | after the backend is stopped (A4), gateway still up | owner, IBKR app |
| **S3** | after the gateway is stopped (A5) | owner, IBKR app |

**Format.** Orders: one sorted line per resting order, `symbol action order_type quantity remaining stop_price limit_price
tif status`, **no ids and no account**. Positions: `symbol quantity`. Files `S0-orders.txt`, `S0-positions.txt`, and so on, in
`/root/cutover`. S2 and S3 are typed by the owner from the IBKR app in the same format. **Every resting protective order's
symbol, side, quantity, type, trigger and status must match S0 exactly**, and every position must show a resting stop.
Any mismatch, unknown or missing coverage aborts (script `a-compare.sh`).

---

## Mandatory preflight corrections (BLOCKING — recorded from Codex's third and fourth notes, 2026-12-19)

None of these has been done. **The owner must not approve the cutover until each is checked off with evidence.** This sheet is a draft
specification, not a runnable procedure, until they are.

1. **Stop coverage must be proven from the broker, not from the app.** The app route (`/api/portfolio/open-orders`) matches *symbols* against
   the database's open trades; it does not check the broker position's direction, instrument and remaining quantity. `a2-snapshot.sh` now
   rejects missing fields, non-resting statuses, zero remaining, unrecognised order types and empty baselines, but that is still the app's
   view. Before approval add and run a **broker-side** verification that, for every actual broker position, confirms: contract identity
   (including option expiry, strike and right), the **opposite** side, quantity coverage, active status and trigger. App and mobile/portal
   representations are normalised and sorted and compared locally. No account or order ids in shared evidence, and no change to any
   existing order. Mere symbol matches, or two identical empty or invalid snapshots, are never accepted.
2. **Host API exclusion is owner-assisted, not proven by the script.** A3b's checks (no published port, no stranger on the backend's
   networks, no host listener, automation listing, request log) are necessary, not sufficient: a host process can still reach a bridge
   address. The owner verifies, with Claude reading the outputs, every SSH session, agent and scheduled job that could reach the host, and
   the preflight chooses the shortest window (S1 from the IBKR app and the backend stopped immediately after the database-only
   quiescence check).
3. **Run the scripts' safe parts against the actual stack before approval.** The tests use stubs. On the live hosts, read-only: the real
   container, network and service names, the `docker inspect` JSON shapes, the authentication of the routes used (GET only), the `crontab`
   and timer shapes, and the `ss`/`nsenter` output. Fix any mismatch. No transfer, stop, start or login is authorised by this item.
   With dashboard login on, run `a0-login.sh` first, then the collector (it sends that session on its four keyed reads), then
   `a0-logout.sh`. **No `FAIL` is excused.** Signing in and out writes a session row in the database: that, with its credentials, is the
   one write the owner approves in this otherwise read-only preflight. The freeze POST is never a preflight test.
   **Use the collector:** as root on **Hetzner only**, outside any cutover window, run `python3 deploy/hetzner/preflight_collector.py`. It is
   read-only by construction (every command is checked against an allowlist; the only request it sends to the application is HTTP GET, from
   inside the backend container), it refuses to run on the Contabo manual-start host, and its report is paste-safe: no secret, key, order or
   account identifier, symbol or raw payload, only names, states, counts, field presence and the distinct status and order-type words. Every
   `FAIL` must be fixed (in the sheet or on the host) and the collector re-run until none remains; every `WARN` is read by hand; the `SUMMARY`
   line goes in the evidence pack.
4. **Prove that the IBKR mobile/portal view does not displace the running Gateway session.** Test once, on a weekend, with the owner's
   explicit approval and the backend in Manual mode, while watching `broker_connected` and the gateway log for a session message. If it
   displaces the session, **stop and redesign the S2/S3 verification** (for example a read-only API client with a distinct client id after
   the backend is stopped, or broker statements) before any cutover.
5. **R1 behaviour under disabled writes is confirmed by test:** the entry halt still sets, no write is ever sent, and cancel and flatten are
   reported unavailable. No R1 implementation has been reviewed yet.
6. **`expected-broker-ips.txt` is the owner-verified list for the Hetzner rollback assertion (`d2-assert-session.sh`), and is a different list
   from the Contabo egress allowlist.** It must contain the addresses the existing Hetzner gateway session actually uses (on 2026-12-19 the
   running session was to `8.17.22.31`, ports 4000 and 4001) **and** the intended destination, each verified by the owner, never taken from a DNS
   lookup. It is a *verification* list only: adding an address to it never widens Contabo's egress, and the Contabo allowlist (G2, primary
   destination only until each further address is separately verified) is never derived from it, or the reverse. Matching is **exact and
   fixed-string** (`grep -Fx`), so a dot in an address is a dot, not "any character".
7. **Validate the `ss` column and process format on the real stack.** `d2-assert-session.sh` parses `ss -Htnp` output: peers appear as
   `[::ffff:8.17.22.31]:4001` for IPv4 sessions (observed on Hetzner on 2026-12-19; the script strips the brackets and the mapped prefix) and the
   owner column as `users:(("java",pid=...,fd=...))`. Before approval, run the read-only `ss` commands in the script against the live gateway
   namespace and confirm the script's parsing accepts the real lines, including the listener on port 4002, with no change to anything.
   The collector's checks `C07` do exactly this, with the same normalisation and the same Java-owner rule as `d2-assert-session.sh`.

---

## Preflight (the day before; read-only, no cutover data moves)

On **H** and **C**, confirm and write down: the transfer alias and path (`olbos-backup:incoming/` on H lands in
`/home/olbosbackup/incoming/` on C); that a 1-byte `preflight-<date>.txt` sent with `scp` arrives and can then be
removed; that `/root/cutover` can be created with mode 700; the free disk on both hosts (twice the dump size); and the
installed `docker`, `psql` and `sha256sum`; and that `expected-broker-ips.txt` exists in the working directory with the **owner-verified** IBKR
addresses (one per line; it comes from G2, never from a DNS lookup). Do the dry run of `a2-snapshot.sh` **only against the backend's read-only
route**; it prints no orders. Fix anything that does not behave before approval.

---

## Part A — Hetzner: freeze, quiesce, record (H)

**A1. Preconditions.** The decisions above are recorded; the 06:10 UTC backup arrived off-site; no one else is logged
into the dashboard or IBKR; **the owner attests, in the evidence pack, that no person, script, CI job or AI agent will
call the Hetzner API or dashboard from A3 until the backend is stopped**; the working directory exists:
```bash
# FILE: a1-prepare.sh
set -euo pipefail
umask 077
WORK="${CUTOVER_WORK:-/root/cutover}"
install -d -m 700 "$WORK"
cd "$WORK"
{ date -u +%FT%TZ; git -C /opt/olbostrade rev-parse HEAD; } > a1-time-commit.txt
docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' ibkr-gateway > prior-restart-policy.txt
test -s prior-restart-policy.txt
docker inspect -f '{{json .HostConfig.RestartPolicy}}' ibkr-gateway > prior-restart-policy.json
test -s prior-restart-policy.json
crontab -l > crontab.before
test -s crontab.before
docker ps --format '{{.Names}} {{.Status}}' > a1-containers.txt
test -s a1-containers.txt
echo "prepared: policy=$(cat prior-restart-policy.txt) containers=$(wc -l < a1-containers.txt)"
```

**A0. Sign in (dashboard login is on: the operator key alone gets HTTP 401).** `a0-login.sh` asks for your dashboard email and
password at the keyboard, keeps only the session token, in a file inside the backend container, and prints neither. Sign out with
`a0-logout.sh` as soon as the reads are done: a **live** session must not travel in the dump (signing out revokes the row; it does not
delete it). Never remove the session file by hand. If `a0-logout.sh` fails, stop; if it cannot be made to work, revoke the session in
the dashboard (Account Center, sessions) and confirm it is gone before continuing. The same three scripts
work on Contabo (C13) with `OLBOS_BACKEND=<the Coolify backend container's name>`.
```bash
# FILE: a0-login.sh
set -euo pipefail
BACKEND="${OLBOS_BACKEND:-olbostrade-backend}"
PROG=$(cat <<'PY'
import json, os, sys, urllib.error, urllib.request
SESSION = "/tmp/cutover-session"
if os.path.lexists(SESSION):
    # signing in again would orphan that session: it stays live, unrevoked, and would travel in the database dump
    sys.exit("HARD STOP: a session file already exists; run a0-logout.sh first")
email, password = sys.stdin.read().split("\n")[:2]
req = urllib.request.Request("http://127.0.0.1:8000/api/auth/login", method="POST",
                             data=json.dumps({"email": email, "password": password}).encode(),
                             headers={"Content-Type": "application/json"})
try:
    reply = urllib.request.urlopen(req, timeout=15)
except urllib.error.HTTPError as e:
    sys.exit(f"HARD STOP: sign-in refused (HTTP {e.code}); 404 means dashboard login is off, which this migration does not expect")
tokens = [h.split(";", 1)[0].split("=", 1)[1] for h in reply.headers.get_all("Set-Cookie") or [] if h.startswith("olbos_session=")]
if len(tokens) != 1 or not tokens[0]:
    sys.exit("HARD STOP: no session was returned")
try:
    fd = os.open(SESSION, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(tokens[0])
except BaseException:
    try:                                           # never leave a live session nobody holds
        out = urllib.request.Request("http://127.0.0.1:8000/api/auth/logout", method="POST", data=b"",
                                     headers={"Cookie": "olbos_session=" + tokens[0]})
        assert json.load(urllib.request.urlopen(out, timeout=15)).get("ok") is True
    except BaseException:
        sys.exit("HARD STOP: the session was neither saved nor revoked. Revoke it in the dashboard (Account Center, sessions) before any dump")
    if os.path.isfile(SESSION):
        os.remove(SESSION)
    sys.exit("HARD STOP: the session could not be saved, so it was revoked")
print("signed in")
PY
)
read -r -p 'Dashboard email: ' EMAIL
read -r -s -p 'Dashboard password: ' PASSWORD
echo
printf '%s\n%s\n' "$EMAIL" "$PASSWORD" | docker exec -i "$BACKEND" python3 -c "$PROG"
unset PASSWORD
```
```bash
# FILE: a0-logout.sh
set -euo pipefail
BACKEND="${OLBOS_BACKEND:-olbostrade-backend}"
docker exec -i "$BACKEND" python3 - <<'PY'
import json, os, sys, urllib.request
if not os.path.exists("/tmp/cutover-session"):
    print("no session file; nothing to sign out"); sys.exit(0)
req = urllib.request.Request("http://127.0.0.1:8000/api/auth/logout", method="POST", data=b"",
                             headers={"Cookie": "olbos_session=" + open("/tmp/cutover-session").read().strip()})
assert json.load(urllib.request.urlopen(req, timeout=15)).get("ok") is True, "HARD STOP: the session was not revoked"
os.remove("/tmp/cutover-session")
print("signed out and the session revoked")
PY
```
**Authoritative read** (Hetzner before A4, and twice on Contabo at C13). It asks for the paper account number without echoing it,
saves the whole answer to a root-only file and prints only the verdict.
```bash
# FILE: read-reconciliation.sh
set -euo pipefail
umask 077
WORK="${CUTOVER_WORK:-/root/cutover}"
BACKEND="${OLBOS_BACKEND:-olbostrade-backend}"
LABEL="${1:-}"; ATTESTATION="${2:-}"
case "$LABEL" in hetzner|contabo-1|contabo-2) ;; *) echo "usage: read-reconciliation.sh hetzner|contabo-1|contabo-2 [attestation.json]" >&2; exit 2 ;; esac
[ -z "$ATTESTATION" ] || test -f "$ATTESTATION"
PROG=$(cat <<'PY'
import json, os, sys, time, urllib.request
account, _, attested = sys.stdin.read().partition("\n")
body = {"expected_account": account.strip(), "attestation": json.loads(attested) if attested.strip() else None}
req = urllib.request.Request("http://127.0.0.1:8000/api/risk/reconciliation/authoritative", method="POST",
    data=json.dumps(body).encode(),
    headers={"Content-Type": "application/json", "X-Api-Key": os.environ["SECRET_KEY"],
             "Cookie": "olbos_session=" + open("/tmp/cutover-session").read().strip()})
verdict = json.load(urllib.request.urlopen(req, timeout=60))
json.dump({"verdict": verdict, "read_at": int(time.time())}, sys.stdout)
for key in ("authoritative", "reasons", "fingerprint", "positions", "resting_orders"):
    print(f"{key}: {verdict.get(key)}", file=sys.stderr)
print("unprotected positions:", len(verdict.get("unprotected_positions") or []), "orphan orders:", len(verdict.get("orphan_orders") or []), file=sys.stderr)
sys.exit(0 if verdict.get("authoritative") is True else 1)
PY
)
install -d -m 700 "$WORK"
read -r -s -p 'IBKR paper account number: ' ACCOUNT
echo
{ printf '%s\n' "$ACCOUNT"; [ -z "$ATTESTATION" ] || cat "$ATTESTATION"; } | docker exec -i "$BACKEND" python3 -c "$PROG" > "$WORK/reconciliation-$LABEL.json.partial"
mv "$WORK/reconciliation-$LABEL.json.partial" "$WORK/reconciliation-$LABEL.json"
echo "saved $WORK/reconciliation-$LABEL.json"
```

**A2. Snapshot script (used for S0 now, and S1 later).** It writes the normalised order lines to a restricted file and
**never prints them**; it aborts if the book was not freshly read, if any position lacks a stop, or if any order is working
that is neither a stop nor the take-profit mirroring one.
```bash
# FILE: a2-snapshot.sh
set -euo pipefail
umask 077
WORK="${CUTOVER_WORK:-/root/cutover}"
NAME="$1"
case "$NAME" in S0|S1) ;; *) echo "usage: a2-snapshot.sh S0|S1" >&2; exit 2 ;; esac
cd "$WORK"
docker exec -i olbostrade-backend python3 - > "$NAME-orders.txt.partial" <<'PY'
import json, os, sys, urllib.request
SESSION = "/tmp/cutover-session"                     # written by a0-login.sh inside this container, removed by a0-logout.sh
signed = {"Cookie": "olbos_session=" + open(SESSION).read().strip()} if os.path.exists(SESSION) else {}
req = urllib.request.Request("http://127.0.0.1:8000/api/portfolio/open-orders",
                             headers={"X-Api-Key": os.environ["SECRET_KEY"], **signed})
d = json.load(urllib.request.urlopen(req, timeout=15))
problems = []
if d.get("available") is not True:
    problems.append("order book unavailable")
if d.get("source") != "refreshed" or d.get("unprotected_is_reliable") is not True:
    problems.append("order book not freshly read")
if d.get("positions_without_stop"):
    problems.append("a position has no stop")
orders = d.get("orders") or []
key = lambda o: (o.get("symbol"), o.get("action"), o.get("remaining"))
stops = [key(o) for o in orders if o.get("order_type") in ("STP", "STP LMT")]
targets = [key(o) for o in orders if o.get("order_type") == "LMT"]
if d.get("order_count") != len(orders) or d.get("protective_order_count") != len(stops):
    problems.append("order counts disagree")
if len(set(targets)) != len(targets) or any(stops.count(t) != 1 for t in targets):      # a take-profit mirrors exactly one stop
    problems.append("a limit order is not the take-profit of exactly one stop")
cols = ("symbol", "action", "order_type", "quantity", "remaining", "stop_price", "limit_price", "tif", "status")
RESTING = {"PreSubmitted", "Submitted"}
for o in orders:
    for c in ("symbol", "action", "order_type", "quantity", "remaining", "status"):
        if o.get(c) in (None, ""):
            problems.append("an order is missing " + c)
    if o.get("status") not in RESTING:
        problems.append("an order is not resting (" + str(o.get("status")) + ")")
    if not (o.get("remaining") or 0) > 0:
        problems.append("an order has no remaining quantity")
    if o.get("order_type") == "LMT":
        if not o.get("limit_price"):
            problems.append("a take-profit has no price")
    elif o.get("order_type") not in ("STP", "STP LMT"):
        problems.append("unrecognised order type " + str(o.get("order_type")))
    elif not o.get("stop_price"):
        problems.append("a stop order has no trigger")
if (d.get("open_position_count") or 0) > 0 and not orders:
    problems.append("positions are open but no stop is resting")
if problems:
    print("HARD STOP: " + "; ".join(sorted(set(problems))), file=sys.stderr)
    sys.exit(1)
rows = sorted(" ".join(str(o.get(c)) for c in cols) for o in orders)
print("\n".join(rows) if rows else "NONE")      # NONE only when there are no positions and no orders
PY
mv "$NAME-orders.txt.partial" "$NAME-orders.txt"
echo "$NAME recorded: $(grep -c . "$NAME-orders.txt" || true) resting orders in $WORK/$NAME-orders.txt (not printed)"
```
Run `bash a0-login.sh` first. If the call still returns 401, **do not look for a key**: take the order lines by hand from the IBKR app (view only) into
`S0-orders.txt` in the same format, and tell Claude. Then the owner writes `S0-positions.txt` (`symbol quantity`) from the IBKR
app. **S0 is taken now: run this and the positions transcription immediately before A3.**
```bash
# FILE: a-compare.sh
set -euo pipefail
WORK="${CUTOVER_WORK:-/root/cutover}"
cd "$WORK"
A="$1"; B="$2"
for f in "$A-orders.txt" "$B-orders.txt" "$A-positions.txt" "$B-positions.txt"; do test -f "$f"; done
test -s "$A-positions.txt"
test -s "$A-orders.txt"           # an empty baseline is never accepted; NONE must be written deliberately
diff -u "$A-orders.txt" "$B-orders.txt"
diff -u "$A-positions.txt" "$B-positions.txt"
echo "$A and $B are identical"
```

**A3. Soft freeze: Manual mode, with confirmed persistence.** The key is read inside the container and never printed.
```bash
# FILE: a3-freeze.sh
set -euo pipefail
WORK="${CUTOVER_WORK:-/root/cutover}"
cd "$WORK"
date -u +%FT%TZ > freeze-time.txt
docker exec -i olbostrade-backend python3 - <<'PY'
import json, os, sys, urllib.request
SESSION = "/tmp/cutover-session"                     # written by a0-login.sh inside this container, removed by a0-logout.sh
signed = {"Cookie": "olbos_session=" + open(SESSION).read().strip()} if os.path.exists(SESSION) else {}
def call(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "X-Api-Key": os.environ["SECRET_KEY"], **signed})
    return json.load(urllib.request.urlopen(req, timeout=15))
r = call("POST", "/api/trade-desk/execution-mode", {"mode": "manual"})
assert r.get("mode") == "manual" and r.get("persistence") == "confirmed", "freeze not confirmed and durable"
assert call("GET", "/api/trade-desk/execution-mode").get("mode") == "manual"
ks = call("GET", "/api/trade-desk/kill-switch")
assert ks.get("engaged") is False, "kill switch state unexpected"
print("manual mode confirmed and persisted; kill switch not engaged; pending approvals:",
      call("GET", "/api/trade-desk/pending").get("count"))
PY
```
Expected: the single confirmation line. A non-zero exit means the freeze is **not** confirmed durable: repeat the script until
it passes; do not continue before. If the POST is refused, **stop and do not use the kill switch.** From now on **nobody** uses
the dashboard, approvals, manual trade or TWS. Record the pending-approvals count; approve or reject none.

**A3b. Exclude every operator and API caller, then wait for quiescence.** Stopping the frontend removes the public UI path
only; the backend API is also reachable from any container on its networks, from the host if a port is published, and from
automation. This script stops the reverse proxy and frontend and then **verifies** the rest.
```bash
# FILE: a3b-exclude.sh
set -euo pipefail
WORK="${CUTOVER_WORK:-/root/cutover}"
cd "${OLBOS_APP_DIR:-/opt/olbostrade}"
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod stop caddy frontend
# 1. no published ports on the backend
ports=$(docker inspect -f '{{json .NetworkSettings.Ports}}' olbostrade-backend)
python3 - "$ports" <<'PY'
import json, sys
bound = {k: v for k, v in (json.loads(sys.argv[1]) or {}).items() if v}
if bound:
    print("HARD STOP: backend has published ports:", sorted(bound), file=sys.stderr); sys.exit(1)
PY
# 2. nothing but backend, db and gateway shares the backend's networks
nets=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' olbostrade-backend)
test -n "$nets"
for n in $nets; do
  members=$(docker network inspect -f '{{range .Containers}}{{.Name}} {{end}}' "$n")
  for m in $members; do
    case "$m" in olbostrade-backend|olbostrade-db|ibkr-gateway) ;; *) echo "HARD STOP: $m is on network $n" >&2; exit 1 ;; esac
  done
done
# 3. no host listener on the API port (necessary, NOT sufficient: a host process can still reach a bridge address)
listeners=$(ss -Htln 'sport = :8000')
test -z "$listeners" || { echo "HARD STOP: host listener on 8000" >&2; exit 1; }
# 4. scheduled automation that could call the API (names only)
{ crontab -l; ls "${CRON_D:-/etc/cron.d}"; systemctl list-timers --all --no-legend; } > "$WORK/a3b-automation.txt"
echo "automation listing saved to $WORK/a3b-automation.txt - the operator reads it and confirms nothing calls the API"
# 5. non-read requests since the freeze (paths only); empty is only meaningful if the access log is on
T=$(cat "$WORK/freeze-time.txt")
logs=$(docker logs --since "$T" olbostrade-backend 2>&1)        # a Docker failure stops the script here
paths=$(grep -oE '"(POST|PUT|PATCH|DELETE) [^ ?"]+' <<<"$logs" || true)    # only "no match" is tolerated
test -z "$paths" || sort <<<"$paths" | uniq -c
```
Expected: no `HARD STOP`; the only non-read request path listed is the Manual-mode POST (if the access log is disabled, this last
check is blind and the owner's attestation in A1 carries it). Read `a3b-automation.txt`: only the backup cron, the memory
sampler and the watchdog (which A5 disables) are expected. **Then take S1 and compare:**
```bash
bash a2-snapshot.sh S1      # then the owner writes S1-positions.txt from the IBKR app
bash a-compare.sh S0 S1
```
and, twice, a minute apart, confirm nothing is in flight:
```bash
# FILE: a3b-quiesce.sh
set -euo pipefail
for i in 1 2; do
  n=$(docker exec olbostrade-db psql -U olbosquant -d olbostrade -v ON_ERROR_STOP=1 -Atc \
      "select count(*) from position_claims where status in ('submitted','unknown')")
  test "$n" = 0 || { echo "HARD STOP: $n unresolved claim(s)" >&2; exit 1; }
  [ "$i" = 2 ] || sleep 60
done
echo "no unresolved claims, twice"
```

**Before A4:** `bash read-reconciliation.sh hetzner` (must be authoritative; this is the `hetzner` evidence section), then
`bash a0-logout.sh`.

**A4. Stop the backend; confirm; S2.**
```bash
# FILE: a4-stop-backend.sh
set -euo pipefail
cd "${OLBOS_APP_DIR:-/opt/olbostrade}"
docker exec olbostrade-backend test ! -e /tmp/cutover-session || { echo "HARD STOP: sign out first (bash a0-logout.sh)" >&2; exit 1; }
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod stop backend
listing=$(docker ps -a --format '{{.Names}} {{.State}}')
test -n "$listing"                                              # docker answered
live=$(awk '$2!="exited" && $2!="created" {print $1 " " $2}' <<<"$listing")    # running, paused, restarting or unknown
if grep -qE 'backend|frontend|caddy' <<<"$live"; then echo "HARD STOP: an application container is not stopped: $(grep -E 'backend|frontend|caddy' <<<"$live")" >&2; exit 1; fi
grep -qx 'olbostrade-db running' <<<"$live" || { echo "HARD STOP: db is not running" >&2; exit 1; }
n=$(docker exec olbostrade-db psql -U olbosquant -d olbostrade -v ON_ERROR_STOP=1 -Atc \
    "select count(*) from position_claims where status in ('submitted','unknown')")
test "$n" = 0
echo "backend stopped; db up; no unresolved claims"
```
The script refuses if any running container's name still contains `backend`, `frontend` or `caddy`, and if the database is not up. The owner now
takes **S2** from the IBKR app (`S2-orders.txt`, `S2-positions.txt`) and runs `bash a-compare.sh S0 S2`.

**A5. Stop Hetzner's gateway in the order that cannot race the watchdog.**
```bash
# FILE: a5-stop-gateway.sh
set -euo pipefail
WORK="${CUTOVER_WORK:-/root/cutover}"
cd "$WORK"
test -s prior-restart-policy.txt && test -s crontab.before          # captured in A1
docker update --restart=no ibkr-gateway                             # 1. nothing can restart it
test "$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' ibkr-gateway)" = no
crontab -l | sed 's|^\([^#].*ibkr_watchdog\.sh.*\)$|#CUTOVER# \1|' | crontab -     # 2. disable the watchdog cron
cron_now=$(crontab -l)
active=$(grep -v '^#' <<<"$cron_now" || true)
if grep -q ibkr_watchdog <<<"$active"; then echo "HARD STOP: watchdog cron still active" >&2; exit 1; fi
rc=0; pgrep -f ibkr_watchdog.sh >/dev/null || rc=$?                # 3. no in-flight run
case "$rc" in
  0) echo "HARD STOP: a watchdog run is in progress; wait for it to exit and re-run this script" >&2; exit 1 ;;
  1) ;;                                                              # no match: nothing is running
  *) echo "HARD STOP: pgrep failed (status $rc); cannot prove no watchdog is running" >&2; exit 1 ;;
esac
timers=$(systemctl list-timers --all --no-legend)
if grep -qiE 'ibkr|gateway' <<<"$timers"; then echo "HARD STOP: a gateway timer exists" >&2; exit 1; fi
docker stop ibkr-gateway                                            # 4. only now
state=$(docker inspect -f 'running={{.State.Running}} restart={{.HostConfig.RestartPolicy.Name}}' ibkr-gateway)
test "$state" = "running=false restart=no" || { echo "HARD STOP: $state" >&2; exit 1; }
echo "gateway stopped, restart policy no, watchdog disabled, no timers"
```
The owner takes **S3** from the IBKR app (stops rest at IBKR server-side and are unaffected) and runs `bash a-compare.sh S0 S3`.
Before any session transfer confirm both hosts are isolated; on **C**:
```bash
# FILE: c-isolation-check.sh
set -euo pipefail
list=$(docker ps -a --format '{{.Names}} {{.State}}')
test -n "$list"                                                      # docker answered
live=$(awk '$2!="exited" && $2!="created" {print $1 " " $2}' <<<"$list")      # running, paused, restarting or unknown
if grep -qiE 'gateway|backend' <<<"$live"; then echo "HARD STOP: gateway or backend not stopped on Contabo: $(grep -iE 'gateway|backend' <<<"$live")" >&2; exit 1; fi
echo "no gateway or backend running on Contabo"
```

**A6. Final dump and exact baseline — fail-closed.** Run on **H** as `bash a6-dump.sh`:
```bash
# FILE: a6-dump.sh
set -euo pipefail
umask 077
WORK="${CUTOVER_WORK:-/root/cutover}"
cd "$WORK"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
DUMP="olbostrade-cutover-$STAMP.dump"
docker exec olbostrade-db pg_dump -U olbosquant -Fc olbostrade > "$DUMP.partial"
mv "$DUMP.partial" "$DUMP"                       # only a pg_dump that exited 0 gets its real name
test -s "$DUMP"
docker exec -i olbostrade-db pg_restore -l < "$DUMP" > "TOC-$STAMP.txt"
test "$(wc -l < "TOC-$STAMP.txt")" -gt 100
q() { docker exec olbostrade-db psql -U olbosquant -d olbostrade -v ON_ERROR_STOP=1 -Atc "$1"; }
q "select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint
   from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1" > "ROWCOUNTS-$STAMP.txt"
test -s "ROWCOUNTS-$STAMP.txt"
q "select version_num from alembic_version" > "ALEMBIC-$STAMP.txt"
test -s "ALEMBIC-$STAMP.txt"
sha256sum "$DUMP" "TOC-$STAMP.txt" "ROWCOUNTS-$STAMP.txt" "ALEMBIC-$STAMP.txt" > "MANIFEST-$STAMP.sha256"
echo "STAMP=$STAMP"
echo "MANIFEST_SHA256=$(sha256sum "MANIFEST-$STAMP.sha256" | cut -d' ' -f1)"
echo "dump=$(stat -c %s "$DUMP") bytes, toc_lines=$(wc -l < "TOC-$STAMP.txt"), tables=$(wc -l < "ROWCOUNTS-$STAMP.txt"), alembic=$(cat "ALEMBIC-$STAMP.txt")"
```
It prints the **`STAMP`** and the **`MANIFEST_SHA256`** (a checksum, not a secret): this is the **source-held checksum**. Carry both to the
Contabo terminal by hand (copy between the two terminals), never in a file that travels with the data. A non-zero exit or a
missing file means **stop**; delete nothing, tell Claude.

**A7. Transfer exactly these five files** (names carry the stamp; no wildcards), then verify on Contabo:
```bash
# FILE: a7-transfer.sh
set -euo pipefail
STAMP="$1"
[[ "$STAMP" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || { echo "bad stamp" >&2; exit 2; }
cd "${CUTOVER_WORK:-/root/cutover}"
scp "olbostrade-cutover-$STAMP.dump" "TOC-$STAMP.txt" "ROWCOUNTS-$STAMP.txt" "ALEMBIC-$STAMP.txt" "MANIFEST-$STAMP.sha256" olbos-backup:incoming/
echo "transferred 5 files for $STAMP"
```

---

## Part B — Contabo: verify, then restore into the empty production database (C)

Preconditions: no backend running; the Coolify app has auto-deploy off; **do not click Redeploy**. The stamp is data supplied by the
operator, validated, and **never sourced from a file**.

**B1. Intake and verification** (also run again, unchanged, as the first step of B2):
```bash
# FILE: b-verify.sh
set -euo pipefail
umask 077
STAMP="$1"; EXPECTED_MANIFEST_SHA="$2"
[[ "$STAMP" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || { echo "bad stamp" >&2; exit 2; }
[[ "$EXPECTED_MANIFEST_SHA" =~ ^[0-9a-f]{64}$ ]] || { echo "bad manifest checksum" >&2; exit 2; }
SRC="${INCOMING_DIR:-/home/olbosbackup/incoming}"
DIR="${CUTOVER_DIR:-/root/olbos-cutover-$STAMP}"
install -d -m 700 "$DIR"
for f in "olbostrade-cutover-$STAMP.dump" "TOC-$STAMP.txt" "ROWCOUNTS-$STAMP.txt" "ALEMBIC-$STAMP.txt" "MANIFEST-$STAMP.sha256"; do
  test -f "$SRC/$f" || test -f "$DIR/$f"
  test -f "$DIR/$f" || cp "$SRC/$f" "$DIR/$f"
done
cd "$DIR"
actual=$(sha256sum "MANIFEST-$STAMP.sha256" | cut -d' ' -f1)
test "$actual" = "$EXPECTED_MANIFEST_SHA" || { echo "HARD STOP: manifest does not match the source-held checksum" >&2; exit 1; }
sha256sum -c "MANIFEST-$STAMP.sha256"
echo "VERIFIED $STAMP in $DIR"
```
Run `bash b-verify.sh <STAMP> <MANIFEST_SHA256>`; every file must print `OK` and the last line must be `VERIFIED …`.

**B2. Restore.** `bash b-restore.sh <STAMP> <MANIFEST_SHA256>` (it exits on the first failure):
```bash
# FILE: b-restore.sh
set -euo pipefail
umask 077
STAMP="$1"; EXPECTED_MANIFEST_SHA="$2"
bash b-verify.sh "$STAMP" "$EXPECTED_MANIFEST_SHA"          # re-verified immediately before the restore
DIR="${CUTOVER_DIR:-/root/olbos-cutover-$STAMP}"
cd "$DIR"
DB=nriucspkld07ozx9bbzqlxk6-db-1
# -- assert this is exactly the intended database, volume, network and image
test "$(docker inspect -f '{{.State.Running}}' $DB)" = true
image=$(docker inspect -f '{{.Config.Image}}' $DB)
case "$image" in *@sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585) ;; *) echo "HARD STOP: unexpected image $image" >&2; exit 1 ;; esac
test "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' $DB)" = olbostrade_contabo_prod_pgdata
test "$(docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' $DB)" = "nriucspkld07ozx9bbzqlxk6_isolated "
test "$(docker network inspect nriucspkld07ozx9bbzqlxk6_isolated -f '{{.Internal}}')" = true
bindings=$(docker inspect -f '{{json .HostConfig.PortBindings}}' $DB)
case "$bindings" in null|'{}') ;; *) echo "HARD STOP: published ports $bindings" >&2; exit 1 ;; esac
test "$(docker inspect -f '{{.State.Status}}' $DB)" = running            # not paused, restarting or unknown
listing=$(docker ps -a --format '{{.Names}} {{.State}}')
test -n "$listing"                                                       # docker answered
project=$(grep '^nriucspkld07ozx9bbzqlxk6' <<<"$listing" || true)         # only "no match" is tolerated
others=$(awk '$1!="nriucspkld07ozx9bbzqlxk6-db-1" && $2!="exited" && $2!="created" {print $1 " " $2}' <<<"$project")
test -z "$others" || { echo "HARD STOP: other project containers are not stopped: $others" >&2; exit 1; }
U=$(docker exec $DB printenv POSTGRES_USER); D=$(docker exec $DB printenv POSTGRES_DB)    # names, not secrets
p() { docker exec $DB psql -U "$U" -d "$D" -v ON_ERROR_STOP=1 -Atc "$1"; }
test "$(p "select count(*) from information_schema.tables where table_schema='public'")" = 0   # empty right now
# -- restore
docker exec -i $DB pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U "$U" -d "$D" < "olbostrade-cutover-$STAMP.dump"
# -- verify
test "$(p "select version_num from alembic_version")" = "$(cat "ALEMBIC-$STAMP.txt")"
p "select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint
   from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1" > "ROWCOUNTS-dest-$STAMP.txt"
diff "ROWCOUNTS-$STAMP.txt" "ROWCOUNTS-dest-$STAMP.txt"
test "$(p "select count(*) from pg_index where not indisvalid")" = 0
test "$(p "select status from execution_events where kind='mode_change' order by created_at desc limit 1")" = manual
echo "RESTORE VERIFIED: manifest re-checked, exit 0, alembic equal, counts equal, 0 invalid indexes, latest mode manual"
```
Expected last line: `RESTORE VERIFIED …`. Anything else is a stop. **Do not start the backend.**

---

## Part C — Contabo gateway, backend attachment, validation, DNS

Every item below is performed **only after the owner's separate cutover approval**, on **C** unless stated, using the repository's tools. The
tools ship **disabled** (`START_ENABLED` and `APPLY_ENABLED` are False; `MANAGEMENT_EXCEPTION_ENABLED` was enabled on 2026-12-20 on the owner's approval and still needs the owner's valid approval file); each is enabled only by a
reviewed change plus the owner's separate approval. Each tool prints fixed labels and never an account, order or container identifier.
**Refusal means stop: nothing here authorises cancelling, modifying or creating an order, and protective stops are never touched.**

### Status of Part C (what is and is not true on 2026-12-20)

| Item | State |
|---|---|
| R1 write guard, reconciliation routes, kill-switch behaviour with writes off | merged, tested |
| Authoritative reconciliation, protective-stop attestation (with ambiguous-OCA refusals) | merged, tested; attestation is a person's statement, never observation |
| G4 audit, startup gate, start tool, firewall apply tool, management exception, cutover gate | merged, activation **disabled**, CI-tested against fakes and a throwaway namespace; owner ran read-only host audit, which refused; no live apply/start verified |
| Private path (L2 rules, compose overlay, holder isolation compose) | merged; owner read-only evidence at `f1cd7a00` showed `br_netfilter` absent at that instant; actual bridge traffic and subsequent module state **unverified** |
| G2 primary destination record (`cdc1.ibllc.com` to `8.17.22.31`, TCP 4000/4001) | recorded; paired offline capture supports seeded primary selection only (`G2_ALLOWLIST_OPTIONS.md`); seed tool merged (#370), live login **unproven** |
| Order screen with a snapshot fingerprint (Codex PR #356), management inventory review (PR #357) | both merged; final live snapshot evidence still required |
| Management-peer inventory collector (`management_inventory.py`) | owner ran read-only collector at `f1cd7a00`: four review candidates, zero mandatory refusals from the collector; **startup audit still failed**; exception remains disabled pending exact-identity review and live runtime proof |
| Unlocked gateway command (the compose files ship the unconditional startup lock) | **not written**; needs its own reviewed change and the owner's approval |
| Cross-session order visibility and perm-id continuity | **unproven** until two Contabo-session reads equal the Hetzner read |
| Final rehearsal | **not done** |

### Steps

**C1 — Host evidence (read-only; the day before).** Clone `main` to a throwaway directory and run `python3 deploy/contabo/gateway_startup_gate.py audit`
and `python3 deploy/contabo/g4_host_netfacts.py` (steps in `G4_HOST_EVIDENCE.md`). Record the commit hash and both outputs. `audit` will refuse
while Coolify's docker-socket peers exist: that is expected until the exception is enabled. If the facts verdict is `BLOCKED` (a
`br_netfilter` that applies forward rules to bridged traffic), **stop**: the private path needs a design decision, not a host-wide sysctl change.

**C2 — Management exception (only after the owner has run `python3 deploy/contabo/management_inventory.py` on Contabo and reviewed its output).** The owner reviews each management
peer's exact identity (full container id, name, image id, risk labels, configuration digest) and writes `/etc/olbos/management-exception.json`
(root-owned, 0400/0600, the exact decision sentence, expiring within 14 days). A redeploy, image update or change to a reviewed peer voids the
exception until re-reviewed; **never click Redeploy on the Contabo production application or any Coolify resource during the window.**

**C3 — Networks and containers (owner, by reviewed commands).** Create the dedicated broker and egress bridges as in `IBKR_EGRESS.md` (internal broker,
no IPv6, `enable_icc=false`, reviewed subnets with no overlap on this shared host), then prepare the new external Gateway settings volume as described in C5 **before creating the Gateway**.
Create the holder and Gateway from `docker-compose.coolify.ibkr-isolated.yml` with the reviewed `PRIVATE_GATEWAY_IP`. The holder is an inert unprivileged
sleep container, not the Gateway; it must be running and healthy for namespace policy installation. Its holder-only start requires a separate
reviewed procedure and approval; **never start the Gateway here**. Keep the backend stopped while preparing its private interface and firewall.
A reviewed sequence must resolve live endpoint identity checks before any backend start; no speculative container start is authorized. The password secret file must be a
single-link file, root-owned, mode 0400/0600, in a root-owned directory, and its content is entered by the owner only (never in chat).

**C4 — Firewall, on this host (`br_netfilter` loaded).** `firewall_apply.py` does **not** apply here; use this order, which the CI rehearsal
runs with synthetic containers. Every `--execute` needs its tool enabled by a reviewed change and the owner's approval. `<ids>` is
`--holder-id … --backend-id … --gateway-id …` (full 64-hex). Drafts go in a new root-only directory, `/root/cutover-drafts` (0700).
1. **Before anything attaches:** `quarantine_apply.py install` (dry run), then `--execute --confirm <12>`; `quarantine_apply.py status`.
2. Start the holder (`HOLDER_START_PROCEDURE.md`), then attach the backend (C7). Both stay quarantined.
3. `ibkr_endpoint_inventory.py --holder-id … --backend-id … --out /root/cutover-drafts/inventory.json`; the owner reads it.
4. `ibkr_compatibility_install.py --destinations deploy/contabo/ibkr-destinations.primary.json --expected-inventory
   /root/cutover-drafts/inventory.json <ids> --draft-activation /root/cutover-drafts/install`; the owner reads and installs the draft with the
   printed `ln -T` command; then `--execute --confirm <first 12 of the sealed digest>`. Only `verified_quarantined` is success.
5. `ibkr_compatibility_release_receipt.py <ids>`, then `--execute --confirm <12>`; the owner records the two printed fingerprints in
   `/etc/olbos/gateway-policy.fingerprint` by hand.
6. `quarantine_apply.py release <ids> --draft-activation /root/cutover-drafts/release`; install the draft; dry run; then
   `--execute --confirm <12>`. Only `released_verified` is success. Keep the printed `release evidence:` JSON: C9 needs it as
   `firewall.release`, beside the install's `status`, `host` and `namespace`.

Any other result is a stop. After a reboot or a Docker restart the Gateway stays down and nothing attaches until the quarantine is
verified again.

**Gateway creation.** Create it with the lock removed only on the owner's separate approval, and before C4 (the approvals bind its container id):
`OPS4_START_UNLOCKED=yes OPS4_HANDOVER_APPROVED=yes docker compose -f docker-compose.coolify.ibkr-isolated.yml -f
docker-compose.coolify.ibkr-start.yml --profile paper-handover create`, with the variables of `HOLDER_START_PROCEDURE.md` step 5. `create`
starts nothing. The password file is owned by uid 1000 (the image user), mode 0400, in the root-only `/etc/olbos/secrets`.

**This removes the lock.** Once created this way, a plain `docker start`, `compose up` or `compose start` runs the vendor even with
`START_ENABLED` False and no approval or activation file: the Python gate does not intercept Docker. Never run any of them on the Gateway,
never hand it to Coolify, and start it only with `gateway_start.py --execute`. Creating it is a separate owner decision.
**Owner decision, 2026-12-23:** this residual risk is accepted and documented; no runtime interlock is required for this migration.

**C5 — Destination decision.** Do not apply any widening of the allowlist. The seeded-server experiment is done (option A makes the vendor ask for
`cdc1`; see `G2_ALLOWLIST_OPTIONS.md`), not live login sufficiency. Seed the NEW external Gateway settings volume before Gateway creation in C3,
using the reviewed `gateway_settings_seed.py` procedure (dry run first, then separately approved `--execute --confirm <volume name>`, require `seeded_verified`).
Do not copy the Hetzner volume or overwrite existing settings. Require reviewed read-only verification of the exact seed before each authorized start;
this verification is not yet a tool and re-running the seed on an existing volume is refused. Record volume and image identity, and re-verify
`8.17.22.31` (Hetzner `getent`, `Peer=`, two public resolvers) within 24 hours of any use. Other destinations stay denied. If login fails, stop.

**C6 — Gateway start (owner at the keyboard, 2FA ready).** **Approvals first**, both as drafts the owner installs with the printed
`ln -T` command: `gateway_start.py --draft-start-approval /root/cutover-drafts/start-approval` (only works while that approval is the one failing
check), then `gateway_start.py --draft-activation /root/cutover-drafts/activation --minutes 30`. Keep the `gate` output taken here, before the
start, as the `startup_gate` evidence for C9 (a running Gateway fails the "never started" checks). First re-read the seeded settings, read-only: `python3 deploy/contabo/gateway_settings_check.py --volume <the Gateway settings volume>` must print `RESULT: verified` (the vendor may have rewritten the file; any other result is a stop). Then run `python3 deploy/contabo/gateway_startup_gate.py gate`: it must show no failed
check other than its own unconditional last one. Then the start tool's dry run: `python3 deploy/contabo/gateway_start.py` (prints
what it verified, starts nothing). Only with the reviewed unlocked command in place, `START_ENABLED` flipped by a reviewed change, and the owner's
activation file bound to the verified state does `--execute --confirm <first 12 characters of the gateway id>` start it. Success is only
`started_verified` (running in the holder's kernel namespace). `contained`, `containment_unverified`, `start_failed` and `exited_after_start` are
stops; `containment_unverified` means treat the container as possibly running and check by hand. The owner approves the 2FA in the IBKR app;
the first login is the only moment two sessions could collide, so Hetzner's gateway is already stopped (Part A) and Rollback A applies if it fails.

**C7 — Private backend attachment (blocked pending reviewed operational sequence).** The authoritative reconciliation route requires a running
backend with private broker connectivity. The private overlay refuses startup with `PRIVATE_PATH_APPROVED=no`. Before C8 a separately approved
read-only attachment must have verified endpoint identities and host/namespace policies, `PRIVATE_PATH_APPROVED=yes`, `EXECUTION_ENABLED=false`,
`BROKER_WRITES_ENABLED=false`, and the manual-start marker present. The overlay runs database migrations at startup; therefore it must not start before
Part B restore checks. Verify Manual mode and zero broker writes. **Do not start the backend or change approval flags just to satisfy this document**;
reviewed wiring and the live rehearsal sequence remain a release blocker.

**C8 — Read-only validation on the Contabo session.** Only after C7 and the separately approved Gateway start: take two
authoritative reconciliation reads through the Contabo session (route `POST /api/risk/reconciliation/authoritative`), compare with S0, and have the
owner inspect each cover order in TWS or the portal for the two properties the read cannot show (attestation). **The Hetzner read and both Contabo
reads must have one fingerprint**; any difference is a stop. Run the merged order screen (PR #356) on the same snapshot.

**C9 — Cutover readiness gate.** Assemble the evidence file described in `CUTOVER_GATE.md` and run `python3 deploy/contabo/cutover_gate.py --evidence
evidence.json`. It must print every check PASS, `cutover_authorized=false`, and an `evidence_digest` the owner's separate, short-lived approval
file binds. A pass is a readiness report, never an approval.

**C10 — DNS and trading activation.** Only after C9 and the owner's cutover approval: private validation, then DNS (`trade.olbos.us`,
Cloudflare-proxied; record the old records first). **Trading activation is a further, separate owner approval** (`BROKER_WRITES_ENABLED` and the
removal of the marker are not part of this sheet).

---

## Part D — Rollback (H and C)

**Rollback A — before any Contabo broker activity or DNS change.** Hetzner's restart policy and cron stay **suppressed** until step 6.
1. **Contabo first**: stop the Contabo backend, then its gateway, preserving volumes, then run `bash c-isolation-check.sh` on **C**. Do not
   touch Hetzner until it prints `no gateway or backend running on Contabo`.
2. **Start Hetzner's gateway only** (its restart policy is still `no`) and record the time:
```bash
# FILE: d1-start-gateway.sh
set -euo pipefail
WORK="${CUTOVER_WORK:-/root/cutover}"
cd "$WORK"
date -u +%FT%TZ > rollback-start.txt
docker start ibkr-gateway
test "$(docker inspect -f '{{.State.Running}}' ibkr-gateway)" = true
echo "gateway started at $(cat rollback-start.txt); owner: approve the IBKR 2FA prompt now"
```
3. After the owner approves 2FA and about 3 minutes, **assert a fresh login, the Java API listener and an established IBKR session**
   (never an older log line, never only the forwarder):
```bash
# FILE: d2-assert-session.sh
set -euo pipefail
T=$(cat "${CUTOVER_WORK:-/root/cutover}/rollback-start.txt")
logs=$(docker logs --since "$T" ibkr-gateway 2>&1)
grep -q 'Login has completed' <<<"$logs"
pid=$(docker inspect -f '{{.State.Pid}}' ibkr-gateway)
test "$pid" -gt 1
listen=$(nsenter -t "$pid" -n ss -Htlnp 'sport = :4002')                                  # the API port, with its owning process
grep -q 'java' <<<"$listen" || { echo "HARD STOP: port 4002 is not owned by the Java process" >&2; exit 1; }
est=$(nsenter -t "$pid" -n ss -Htnp state established '( dport = :4000 or dport = :4001 )')
good=0
while read -r _ _ _ peer owner; do
  ip="${peer%:*}"; ip="${ip#[}"; ip="${ip%]}"; ip="${ip#::ffff:}"      # ss shows IPv4 peers as [::ffff:a.b.c.d]
  [ -n "$ip" ] || continue
  grep -Fxq -- "$ip" "${CUTOVER_WORK:-/root/cutover}/expected-broker-ips.txt" && grep -q 'java' <<<"$owner" && good=1
done <<<"$est"
test "$good" = 1 || { echo "HARD STOP: no Java-owned session to an owner-verified broker address" >&2; exit 1; }
echo "FRESH LOGIN, JAVA LISTENER AND IBKR SESSION OK"
```
   Anything else: do not start the backend; tell Claude.
4. The owner verifies the IBKR app's book equals **S0** (`a-compare.sh S0` against a new transcription) and that no second session exists.
5. Start the backend (mode stays **Manual**), then the proxy and frontend, and assert healthy and connected without printing the payload:
```bash
# FILE: d3-start-app.sh
set -euo pipefail
cd "${OLBOS_APP_DIR:-/opt/olbostrade}"
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod start backend
sleep 120
docker exec olbostrade-backend python3 -c '
import json, urllib.request as u
d = json.load(u.urlopen("http://127.0.0.1:8000/health", timeout=8))
assert d.get("broker_connected") is True
print("backend healthy and broker connected")'
docker compose -f docker-compose.hetzner.yml --env-file backend/.env.prod start frontend caddy
```
   Wait one reconciliation interval (about 5 minutes); the dashboard's positions, orders and Stop coverage must still equal S0.
6. **Only now** restore the recorded automation, deliberately:
```bash
# FILE: d4-restore-automation.sh
set -euo pipefail
cd "${CUTOVER_WORK:-/root/cutover}"
name=$(cat prior-restart-policy.txt)
if [ "$name" = on-failure ]; then
  retries=$(python3 -c 'import json,sys; print(json.load(open("prior-restart-policy.json"))["MaximumRetryCount"])')
  [ "$retries" = 0 ] || name="on-failure:$retries"
fi
docker update --restart="$name" ibkr-gateway
now=$(docker inspect -f '{{json .HostConfig.RestartPolicy}}' ibkr-gateway)
test "$now" = "$(cat prior-restart-policy.json)" || { echo "HARD STOP: restart policy differs from the captured one" >&2; exit 1; }
crontab crontab.before
cron_now=$(crontab -l)
test "$cron_now" = "$(cat crontab.before)" || { echo "HARD STOP: crontab differs from the captured one" >&2; exit 1; }
echo "restart policy and cron restored"
```
   The mode stays Manual until the owner raises it through the normal workflow.

**Rollback B — after Contabo has written data, connected a broker or DNS has moved:** do **not** restart Hetzner's stale database. Stop Contabo's
writers, reconcile broker state, preserve the new data, and recover forward or reverse-sync with the owner's approval. Never run two
execution instances.

---

## Evidence pack (no secrets, account numbers or row contents)

| Item | Value |
|---|---|
| Explicit decisions: server trust, credentials on the Contabo host, R1, preflight | |
| **Mandatory preflight corrections 1 to 7 checked off with evidence** | |
| Owner attestation: no person, script, CI job or AI agent touches the Hetzner API from A3 | |
| Hetzner commit / Alembic before; time of freeze; `manual` and `confirmed` (A3) | |
| API exclusion result (A3b), automation listing reviewed, claims clean twice and after the backend stop | |
| Snapshots S0, S1, S2, S3 compared exact (`a-compare.sh` output) | |
| Prior restart policy captured; `restart=no` before the stop; watchdog disabled and not running | |
| `STAMP`, source-held `MANIFEST_SHA256`, dump size, toc lines, table count | |
| `VERIFIED …` and `RESTORE VERIFIED …` lines; row-count `diff` empty; latest mode `manual` | |
| Contabo isolation check before session transfer | |
| Part C evidence links (R1, G2, G3, G4, attachment, reconciliation) | |
| Host evidence (`audit` and `g4_host_netfacts` outputs, commit hash) on the existing Contabo VPS | |
| Management exception rows reviewed by the owner (C2) and the owner's recorded trust decision | |
| Firewall plan digest, applied result and the fingerprints the owner recorded (C4) | |
| Destination decision (G2/G3 options) and the re-verification time of `8.17.22.31` (C5) | |
| Start gate output, start-tool result (`started_verified`) and the first session evidence (C6) | |
| Hetzner and two Contabo-session reconciliation fingerprints (one value), order screen and attestation (C8) | |
| `cutover_gate.py` output with its `evidence_digest` (C9) | |
| Rollback A timing and `FRESH LOGIN, JAVA LISTENER AND IBKR SESSION OK` (if drilled) | |
| Owner's cutover approval (separate from trading activation) | |
