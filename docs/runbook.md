# OlbosTrade — Operations Runbook

Paper-pilot release gates and evidence: [PAPER_PILOT_READINESS.md](PAPER_PILOT_READINESS.md).

For the person at the keyboard when something is wrong, who may not be the
person who broke it.

Every procedure here has been run against production. Where something is
believed but unproven, it says so — an unverified step in a runbook is worse
than an absent one, because it gets trusted under pressure.

Production: `http://46.224.0.213` · Hetzner · IBKR **paper** account `****6720`

---

## First: read the state

```bash
curl -s http://46.224.0.213/api/health/detail | python3 -m json.tool
```

`status`, `database.connected`, `ibkr.connected`, `scanner.alive` and
`scanner.last_tick_age_seconds` answer most questions in one call. A scanner
tick age above a couple of minutes means the background loop is wedged.

```bash
curl -s http://46.224.0.213/api/portfolio/heat | python3 -m json.tool
```

Read `heat_overstated` alongside `portfolio_heat_pct`. When it is `true`, some
position lacks a trustworthy stop and its risk is reported as full notional —
the heat figure is an upper bound, not a measurement. `unstopped_position_count`
says how many.

---

## IBKR shows `connected: false`

Symptoms: `accounts: []`, and the log repeating

```
API connection failed: TimeoutError()
Broker reconnect failed: Is TWS/Gateway running on ibkr-gateway:4004?
```

**Restart the gateway alone first.**

```bash
ssh root@46.224.0.213 'docker restart ibkr-gateway'
```

Then wait and re-read `/api/health/detail`. Verified 2026-08-30: IBC completed
a clean login and the backend's own reconnect loop picked it up without a
backend restart — `connected: true`, 184 account values cached.

**Do not restart the backend first.** A backend restart drops and
re-establishes the very connection that keeps failing, and this system has a
recorded history of that making things worse. Only restart the backend if the
gateway is confirmed logged in and the app still cannot reach it.

### The gateway is "Up" but never logs in — check the login screen

A restart only helps when the failure is a hung session. If a restart brings back
the same failure, and the log shows `Login attempt: 1` / `Authenticating...` and
then nothing — no `Login has completed` — the login window is waiting on a
dialog. Read it before restarting again: every extra attempt is another login.

The container has no screen tools and no VNC. A throwaway container sharing the
gateway's network can take one screenshot (no credentials, nothing mounted
except the output folder), then be removed:

```bash
mkdir -p /root/gw-shot && docker run --rm --network container:ibkr-gateway -e DISPLAY=:1 \
  -v /root/gw-shot:/out alpine:3.20 sh -c \
  'apk add --no-cache xwd imagemagick >/dev/null && xwd -root -silent | convert xwd:- /out/gw.png'
# copy it to your own machine with scp, look at it, then:
rm -rf /root/gw-shot; docker rmi alpine:3.20
```

**2026-12-18: "The version of the application you are running, 1045.1g, is no
longer supported."** IBKR had retired Gateway 10.45. The text appears only on the
screen — it is **not in `docker logs`**, so grepping the log for it finds nothing.
The only log clue is the untitled `** no title **` dialog IBC reports opening
right after `Authenticating...`. The Gateway was down from about 00:05 UTC; four
watchdog restarts could not help and its breaker opened at about 07:00.

The fix is a newer image, not a restart. The production gateway is a hand-started
`docker run` (no compose project), so use the script, which dry-runs by default:

```bash
bash deploy/hetzner/replace_ibkr_gateway.sh \
     --image ghcr.io/gnzsnz/ib-gateway@sha256:<digest> --volume ibkr-gateway_ibkr_settings_<tag>
# review the plan, then the same command with --apply (outside market hours)
```

Two traps, both hit on the day and both encoded in the script:

- **A new, empty settings volume is required.** The image installs the Gateway
  inside `/home/ibgateway/Jts`; mounting the old volume over it hides the new
  install (`Offline TWS/Gateway version … is not installed: can't find jars
  folder`).
- **Do not copy `IB_GATEWAY_VERSION` / `TWS_MAJOR_VRSN`** from the old container.
  `docker inspect` shows them but they belong to the image.

After `--apply`, wait about 3 minutes and read `Login has completed`, port 4002
listening, then `broker_connected`. The backend can take a further minute or two
to reconnect — **do not roll back on the first read.** The 2026-12-18 swap was
rolled back once for exactly that reason while the new Gateway was healthy.

Resolved on 2026-12-18 with image 10.50.1l (index digest `4fd5f2c8…`, linux/amd64
manifest `5b91c20f…`). The previous container, volume and a settings backup were
kept for a few days, then can be removed.

### `remove Client 2` in the gateway log

Expect to see this **even on a healthy connection** — it reappears immediately
after a clean login. Root cause is unresolved.

A successful reconnect is not evidence it is fixed. On 2026-08-25 the same
signature began benign and escalated to a 1654-deep P0 request queue and a
genuinely blocked trade. If the P0 queue is climbing and timeouts are the
majority, treat it as the acute form and escalate.

---

## The equity scan is slow, or returns 504

**Do not raise the concurrency cap.** This is the trap.

`equity_scan_engine.SCAN_CONCURRENCY` is deliberately **8**. It was previously
an unbounded `asyncio.gather` over all ~100 watchlist tickers, which produced a
130s scan and an nginx 504 while the work carried on invisibly behind it.
Capping at 8 with a 20s per-ticker deadline took the same scan to **7.6s**.

Less parallelism is faster here because the providers are rate-limited:
100 simultaneous requests mostly sit queued and retrying, while 8 get served.
Raising the cap will make it slower again.

Time a scan with:

```bash
curl -s -o /tmp/scan.json -w "%{http_code} %{time_total}s\n" \
  -X POST http://46.224.0.213/api/equity/scan
```

A ticker that exceeds its deadline is dropped and logged by name
(`equity scan: XYZ exceeded 20s — skipped`). A partial scan is expected
behaviour, not a fault.

Note the background scanner runs this same code every 15 minutes.

---

## Orphaned protective orders

Resting stop orders with no matching position. They block
`GET /api/rotation/preflight` from reaching 13/13, which in turn blocks the
capital-rotation approval path.

Check:

```bash
curl -s http://46.224.0.213/api/portfolio/open-orders | python3 -m json.tool
curl -s http://46.224.0.213/api/rotation/preflight  | python3 -m json.tool
```

Cancel (needs the Operator API Key — set it in a shell variable so it stays
out of history):

```bash
curl -s -X POST http://46.224.0.213/api/portfolio/cancel-orders \
  -H 'Content-Type: application/json' -H "X-Api-Key: $OLBOS_KEY" \
  -d '{"order_ids": [122820]}' | python3 -m json.tool
```

**Do this during regular trading hours.** On 2026-08-29 a Saturday cancel of
all 20 changed nothing — every order was still live on the next refreshed
read, with no error. A single-order probe through this route returned
`STILL OPEN — IBKR did not cancel it`, so the refusal is IBKR-side.
The leading theory is that IBKR will not cancel a `PreSubmitted` stop outside
RTH. **Unproven** — a market-hours retry is the test.

Try one order before all of them, so a failure is diagnosable.

The route refuses to cancel any order protecting a live position. That guard
is deliberate: cancelling a resting stop is the one action here that increases
risk rather than reducing it.

---

## Deploying

A deploy is **two stages, in this order**. The script does not pull; you pull,
then you run the script the pull produced.

```bash
# 1. update the checkout — a plain ssh command, not inside the script
ssh root@46.224.0.213 'cd /opt/olbostrade && git pull --ff-only origin main'

# 2. deploy that checkout
ssh root@46.224.0.213 'cd /opt/olbostrade && nohup bash deploy/hetzner/update.sh > /tmp/deploy.log 2>&1 &'
```

### Entry halt and cancellation outcomes

An engaged kill switch invalidates entry permits already held by requests,
queued dispatches and IBKR retry loops. Resetting does not revive that work;
an entry must be evaluated again. Reviewed manual closes and emergency
flattening remain exempt from the entry halt, and any order submission nobody
has classified is treated as an entry (it fails closed).

IBKR limit-order replacement requires a confirmed zero-fill cancellation.
For bracket orders, old children must also be confirmed terminal and unfilled.
A parent that fills while cancellation is pending keeps its protective
children. Cancellation confirmation has a shared ten-second bound; if the
outcome is still unknown, the response is `pending`, not `cancelled`, and the
entry's position claim is marked `unknown`. `Inactive` alone is not accepted as
cancellation evidence. A terminal partial fill is never replaced.

**How an `unknown` claim clears.** Not by waiting, and not by a person unless
nothing else can. Every position-reconciliation cycle (IBKR scope) looks at
each unresolved claim and releases it only on broker evidence:

* the broker holds the underlying and an `open` trade row records it; or
* the broker holds nothing, no open or pending trade row exists, the claim is
  past the 120 s settle window, and a fresh network read of positions and
  working orders (`confirm_symbol_flat`, not the local cache) shows neither.

Anything else leaves the claim in place: a position with no recording row (the
adoption case), a pending row, a claim inside the settle window, and any read
that failed or timed out. Each automatic release writes a `claim_resolved`
event (`released_by_evidence`) naming the evidence; a manual release still
writes `claim_override`, so the two are distinguishable. Manual release on
Brokers → Blocked Entries remains the last resort, after checking IBKR Orders
and Portfolio for the ticker.

These are process-local interlocks for the current single-worker deployment,
not a distributed OMS. They do not fix partial-fill ledger accounting (an
equity partial is still reported as `filled` with the counts in the message and
recorded at the planned quantity) or organization-to-account routing. No
migration or new environment variables are required; a backend rebuild/restart
applies the change.

### Reconciliation entry gate: off, observe, enforce

Before an IBKR **entry** order is sent, the gate asks whether the desk's picture
of the account (single-operator rows against IBKR's positions) agrees with the
broker's. `RECONCILIATION_ENTRY_GATE_MODE` in `backend/.env.prod` (case
insensitive; changing it needs a backend restart; anything other than the three
values fails startup instead of silently meaning off):

| Mode | Behaviour |
|---|---|
| `off` | never evaluated |
| `observe` (default) | evaluated before each entry send; what would have been vetoed, and every check that could not be made, is **recorded**; nothing is blocked. Bounded to 3 s and can never raise into the entry. |
| `enforce` | the entry is vetoed (`reconciliation_unresolved`) when the book disagrees, or (`reconciliation_unavailable`) when it cannot be checked: broker unreadable, database unreadable, timeout, error. "Could not check" is never "clean". |

**Closes and emergency flattening are never evaluated in any mode.** A veto
releases the entry's unsent claim and returns a blocked entry.

A position that has just filled but whose row is still `pending` (up to a fill
poll, about 30 s) is *explained*, not counted, for untracked and size findings.
A pending row never explains a flipped position or a phantom row.

**Reading what observe collected** (a clean check writes nothing):

```bash
# in the app, signed in: GET /api/admin/entry-gate/records?days=7
docker logs olbostrade-backend 2>&1 | grep ENTRY_GATE | tail -20      # lost on redeploy; the API/DB is durable
```

Each record carries its scope (`single-operator`), the ticker and asset type of
the entry, the mode, categorised `reasons` (`untracked_at_broker:SYM`,
`phantom_in_db:SYM`, `quantity_mismatch:SYM`, `direction_mismatch:SYM`,
`direction_unverified:SYM`, `unclassified`), what was `explained`, and for
unreadable checks the `unavailable_cause` (`broker_unavailable`,
`db_unavailable`, `timeout`, `error:<Type>`).

**Drill it without trading.** `GET /api/admin/entry-gate` (signed in, read-only,
sends and records nothing) runs the same evaluation now and says what an entry
would meet in each mode. Run it clean, then with a real problem or a lost
broker connection, then after recovery.

**Do not enable `enforce` until all of these are true** (a quiet day on its own
is not evidence):

1. Observe has run through several full sessions, including an open and a close.
2. Every `would_veto` has been read and its cause understood; none is a false
   positive that enforcing would turn into a blocked legitimate entry.
3. Every `unavailable` has a known cause, and the count is low enough that
   "could not check" blocking entries is acceptable.
4. The policy question is decided with data: enforce vetoes on a finding
   **anywhere** in the book, not only on the entry's own ticker. The records show
   how often a would-veto concerned a different ticker than the entry.
5. The drill has been run through a known mismatch, a disconnect (outside market
   hours) and the recovery, and the answer returned to clean each time.

To enforce: set `RECONCILIATION_ENTRY_GATE_MODE=enforce`, restart the backend
outside 09:30-16:00 ET. To roll back: set `observe` (or `off`) and restart.

Known limits: IBKR positions come from a local cache (`ib.portfolio()`) that can
be empty without raising right after a reconnect, which can read as clean when
nothing is tracked in the database either; and an entry whose order has been
sent but whose row is not yet written looks untracked for that instant. Observe
shows how often either matters.

### Why the pull is a separate stage

`update.sh` used to run `git pull origin main` as its own first step, which
rewrote **the file bash was executing**. Bash reads a script in chunks: it
reads some, runs it, and seeks back for more. Git updates a file in place —
same inode — so replacing it mid-run means the next read comes from a
different, longer file at a stale byte offset. Reproduced at the exact sizes
involved (4501 → 6328 bytes): steps 2 through 5 never ran, garbage commands
executed, exit 127.

A deploy that silently skips its own migration step is the worst shape that
bug could take, so the pull moved out. Step 1 of the script now **fetches and
compares instead**, and refuses to deploy when `HEAD` is not `origin/main`:

```
[1/6] Verifying the checkout is current...
      ❌ Refusing to deploy: this checkout is not origin/main.
         HEAD        <sha>
         origin/main <sha>
         Run:  git pull --ff-only origin main
```

That is a clean exit 1 before anything is built or restarted — the old image
keeps serving. `--ff-only` on the pull is deliberate: a deploy checkout should
never be producing a merge commit, and if it cannot fast-forward, something is
wrong with the checkout and not with the deploy.

`backend/tests/test_update_script_deploys_in_order.py` pins all three
properties — that the script never pulls, that a stale checkout refuses, and
that a current one proceeds.

### Running it

Run it detached. A foreground deploy over SSH has repeatedly died mid-build on
a dropped connection, leaving you unsure whether it finished. Poll instead:

```bash
ssh root@46.224.0.213 'tail -5 /tmp/deploy.log'
```

Wait for `✅ Update complete`, then check `/api/health/detail`.

**Expect IBKR to need a moment after every deploy**, and occasionally a gateway
restart — the container restart drops the broker connection.

### Migrations run from the new image, before it starts serving

`update.sh` does this itself now, and the order is the point:

```
[2/6] build          ← the new image, containing the new revision
[3/6] alembic upgrade head   ← in a throwaway container from THAT image
[4/6] up -d          ← only now does new code start serving
[5/6] alembic current        ← verify, in case up -d recreated the database
```

It used to start containers at step 3 and migrate at step 4, so between them
the new code was live against the old schema. For the position-claims table
(`0040`) that meant Stage 3 failing closed — **new entries refused** — for the
length of a deploy. Exits, fill polling, reconciliation and the kill switch
were unaffected then and are unaffected now: nothing outside the entry path
consults claims, and `test_only_the_entry_path_consults_the_claim` pins that.

**Do not "pre-apply" a migration with `docker exec`.** An earlier version of
this runbook said to run:

```bash
docker exec olbostrade-backend python3 -m alembic upgrade head   # ← WRONG
```

That executes inside the container **still running the old image**, which does
not contain a revision that arrives with this deploy. It exits 0 having
applied nothing, and reports success. A command that looks like it closed the
window and did not is worse than no command, because it is believed. The
migration has to come from the image just built, which is what step 3 does:

```bash
docker compose -f docker-compose.hetzner.yml run --rm --no-deps backend \
  python3 -m alembic upgrade head
```

`--no-deps` because `olbostrade-db` is already up in a normal deploy and must
not be recreated underneath the running backend. If the database is *not* up,
start it first with `up -d olbostrade-db` rather than dropping `--no-deps`.

#### If the migration fails

The deploy stops at step 3, before any new container starts. `set -euo
pipefail` is on and that line is deliberately unguarded, so the old image
keeps serving the schema it was built for — a working system, not a degraded
one. Fix the migration and re-run; there is nothing to roll back, because
nothing was swapped.

If new code is *already* serving without its table (someone ran the old
ordering, or step 4 recreated the database), entries refuse with
`entry_guard_unavailable` while monitoring and exits keep working. That is the
safe direction but not a state to sit in: apply the migration, or roll the
image back.

#### Unresolved position claims

A claim in `submitted` or `unknown` blocks **new entries** on that position
(exits, fill polling, reconciliation and the kill switch are unaffected).
Two things clear them.

**Automatically**, if the broker can answer. A sweep runs at startup and every
5 minutes, asks the broker whether it holds an order carrying the claim's
`client_order_id`, and releases the claim only on an authoritative "no such
order" past a 120-second settle window. Everything else leaves it blocked.
Look for `Claim reconciliation sweep` in the logs.

It cannot answer for:

| case | why |
|---|---|
| IBKR claims | no client-id lookup, so absence is never established |
| **equity** claims | `place_equity_order` sends no client id, so nothing carries the key |
| broker unreachable, 5xx, 429, timeout | not an answer |
| the order is real | correctly held for position reconciliation |

When a sweep exhausts its retries it logs **CRITICAL** naming each blocked
position and pointing here.

**By hand**, for the ones it cannot. Authenticated, audited, and it records
who and why in `execution_events` (kind `claim_override`) in the same
transaction as the release:

```bash
# What is blocking entries
curl -s -b "$SESSION_COOKIE" https://<host>/api/admin/position-claims | jq

# Clear one, once the order's fate is actually known
curl -s -b "$SESSION_COOKIE" -X POST \
  https://<host>/api/admin/position-claims/<claim_token>/release \
  -H 'Content-Type: application/json' \
  -d '{"reason":"venue confirmed no fill by phone"}'
```

The reason is required and cannot be blank. Identity comes from the session,
never from the request body — **with `AUTH_ENABLED` off there is no identity
to record and the release is refused with 403**, because an override
attributed to nobody is not an audit trail. Releasing re-opens the position to
a new entry, so only do it once you know the order did not fill.

---

---

## Things that are true and easy to get wrong

- **`heat_overstated: true` means the heat number is an upper bound.** Do not
  quote the percentage without it.
- **A reconciler-adopted position has `entry == stop`.** Anything reading
  `Trade.long_strike` as a stop must go through
  `portfolio_engine.equity_stop_distance()`, which rejects that shape.
  Read literally, those rows report roughly zero risk.
- **`Unknown` is not a sector** and never blocks a concentration check. See
  `is_cappable_sector()`.
- **Capital Rotation can recommend but never execute.** The close functions
  refuse a `position_rotation`-labelled close without an approval token, and
  the only route that mints one is the explicit approve endpoint.
- **Options POP is real** (Black-Scholes `norm.cdf(d2)`), risk-neutral, and
  options-only. Equity signals have no POP.
