# Contabo cutover plan — target this weekend (19–20 Dec 2026), fallback Christmas weekend

Status: **PLAN, not an approval.** Hetzner stays production until every gate below
is green and the owner separately approves the cutover. Nothing here authorises
login to IBKR from Contabo, enabling execution, a DNS change or stopping Hetzner.
The procedure itself is `docs/MIGRATE_HETZNER_TO_CONTABO.md` (amended single paper
account handover); this file is the calendar and the go/no-go.

Written 2026-12-19. Owner decision (revised the same day): *move this weekend and
retire Hetzner, but only after the gateway network gates pass review.* "Retire" means
**stopped and kept intact for one to two trading weeks**, then cancelled; it is not
deleted at cutover, so rollback stays possible. If the gates are not green in time the
window moves to the fallback; the gates are not waived.

## Windows

**Primary: Sunday 20 Dec** (cutover starts after a Sunday-morning go/no-go; Saturday is
for closing the gates). The market is closed until Monday 21 Dec 14:30 UTC, so a cutover
that starts by about 08:00 UTC Sunday has the whole day, plus Sunday night, to roll back.
Starting later than about 14:00 UTC Sunday is a no-go: too little room to roll back.

**Fallback: Christmas weekend.** US markets are closed all day Friday 25 Dec and close
early on Thursday 24 Dec (13:00 ET, about 18:00 UTC), so the window runs from Thursday
~18:00 UTC to Monday 28 Dec 14:30 UTC. Cutover Saturday 26 Dec, Friday and Sunday as
buffer, go/no-go Wednesday 23 Dec. A second fallback is 2–3 Jan 2027 (Friday 1 Jan is a
market holiday). Hetzner keeps running throughout; waiting costs time only.

## Calendar

| When (UTC) | What | Who |
|---|---|---|
| Sat 19 Dec, now | **Owner decisions today:** accept or reject Contabo after the incident (the reply is still pending; deadline Mon 21 Dec); the four account checks (password, API credentials, VNC, incident reply). Hetzner cleanup. Confirm positions and stops match the IBKR mobile app. Provide and verify the IBKR region and destination list (G2). | Owner |
| Sat 19 Dec | Codex: mark #329 ready; deliver G2 proposal, G3 DNS evidence, G4 startup-order change. Claude: independent review of each as it lands. Rehearsal restore of the latest dump on Contabo, no IBKR login. | Codex, Claude |
| Sat 19 Dec night | Pre-window: lower the DNS TTL (approved change, old records written down), verify the off-site backup copy, fresh dump with exact row counts, kill switch on, autopilot off. | Owner, Claude |
| Sun 20 Dec ~07:00 | **Go / no-go** against the checklist below. Any unchecked item is a no-go. | Owner decides |
| Sun 20 Dec 08:00–14:00 | **Cutover**, runbook steps 1–9. Ends with execution disabled and kill switch on. | Owner with phone for 2FA |
| Sun 20 Dec afternoon–night | Rollback window and post-move checks. | Owner |
| Mon 21 Dec 14:30 | Market opens. Contabo trading is **still disabled** unless a separate activation approval was given and its checks passed. Hetzner stopped, intact. | — |
| Week of 21 Dec | Hetzner stays stopped, intact. Watch Contabo for a full trading week; activation approval is separate. | Owner |
| After ≥1 clean week | Cancel Hetzner (owner's call). | Owner |

## Go / no-go checklist (all must be true by Sunday 20 Dec 07:00 UTC)

**Server trust**
- [ ] Contabo replied to the incident report, or the owner has accepted the residual risk in writing, or a fresh VPS is in use.
- [ ] Owner completed: account password change, API credentials check, VNC password/disable.
- [ ] SSH hardening, ufw (22/80/443 only) and Coolify settings re-verified from Hetzner as the outside vantage point.

**Gateway network gates (offline evidence exists only for the lab; each needs real-host evidence)**
- [ ] **G1** PR #329 reviewed, marked ready and merged (related-ICMP rule, exact 4004 diagnostic API path, namespace restart containment). Claude review: no material findings, 2026-12-19.
- [ ] **G2** Real IBKR destination addresses and account region chosen and **independently verified** by the owner (not inferred from DNS), with TTL/expiry noted. The lab uses the placeholder 8.8.8.8.
- [ ] **G3** DNS decision: fixed host mappings cover every name the gateway needs, tested with a real gateway start that does **not** log in, or an approved alternative. DNS is fully blocked in the namespace policy.
- [ ] **G4** Policy installed **before** the vendor process starts, and surviving restart and reboot, on the real host (the lab only proves this for an idle test container).
- [ ] Image pin is 10.50.1l (`5b91c20f…`); a fresh, empty settings volume is used (see `docs/runbook.md`).
- [ ] Independent review of the final gateway change set.

**Data and app**
- [ ] Rehearsal restore of the latest dump on Contabo at the current Alembic head: exit 0, revision equal, exact row counts equal. Commit and image used are the ones the cutover will use.
- [ ] Hetzner off-site backup copy is current (nightly copy verified).

**Broker state**
- [ ] Every open position has a protective stop resting at IBKR, confirmed in the app ("Stop coverage") **and** independently in the broker's own order list.
- [ ] No open order the owner does not understand.

**Owner**
- [ ] Separate written approval for the cutover (production cutover, not trading activation).
- [ ] Owner is reachable for the whole window with the phone that approves IBKR two-factor prompts.

Any unchecked item is a **no-go**: stay on Hetzner and use the fallback window. The gateway gates (G1–G4) are not waived by the owner's wish to move this weekend; if they cannot be proven in time, the weekend moves, not the gates.

## Stop conditions

Unchanged from the runbook: a stop missing at IBKR; any position/order/stop that differs
after the Contabo login; unexpected account identity; a read/write API when read-only was
required; a published API or VNC port; egress to an unapproved address; restore exit
code non-zero or counts differing; a second gateway session; the operator unable to
approve 2FA in time. One gateway session at a time, never two.

## What this plan deliberately does not do

- Enable execution on Contabo. That is a separate activation approval (exactly one
  eligible engine, a gateway able to place and maintain orders, reconciled protective
  exits). Read-only mode cannot maintain stops.
- Touch the live Hetzner gateway except by the runbook's step 2.
- Delete anything on Hetzner. It stays stopped but intact for one to two trading weeks, then the owner cancels it.

## Evidence to record

Commit SHA and image digests used, exact row counts before/after, restore exit code,
checksum of the dump, the verified destination list and who verified it, timestamps of
each runbook step, and the go/no-go results. No account numbers, identifiers or secrets.
