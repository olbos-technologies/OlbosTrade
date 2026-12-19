# Contabo cutover plan — target Saturday 26 December 2026

Status: **PLAN, not an approval.** Hetzner stays production until every gate below
is green and the owner separately approves the cutover. Nothing here authorises
login to IBKR from Contabo, enabling execution, a DNS change or stopping Hetzner.
The procedure itself is `docs/MIGRATE_HETZNER_TO_CONTABO.md` (amended single paper
account handover); this file is the calendar and the go/no-go.

Written 2026-12-19. Owner decision: *keep Hetzner as production; plan next
weekend.* A same-weekend (19–20 Dec) move was assessed and rejected: the gateway
network gates below were not closed.

## Why the Christmas weekend

US markets are closed all day Friday 25 Dec (Christmas) and close early on
Thursday 24 Dec (13:00 ET, about 18:00 UTC). The window therefore runs from
Thursday ~18:00 UTC to Monday 28 Dec 14:30 UTC (the open): a day longer than a
normal weekend. The cutover starts Saturday 26 Dec; Friday and Sunday are buffer.

If the go/no-go on Wednesday 23 Dec is not green, the fallback window is
Saturday 2 – Sunday 3 Jan 2027 (Friday 1 Jan is a market holiday). Hetzner keeps
running meanwhile; waiting costs time only.

## Calendar

| When (UTC) | What | Who |
|---|---|---|
| Sat 19 – Sun 20 Dec | Stabilise Hetzner, **no deploys.** Hetzner cleanup (temporary settings file, screenshot folder, helper image). Confirm app positions and stops match the IBKR mobile app (view only). Contabo account checks: password, API credentials, VNC, incident reply. | Owner |
| Mon 21 Dec | **Server decision (deadline).** Contabo cleared its incident and the checks are clean → stay. Otherwise order a fresh VPS and repeat the hardening; the gateway gates then re-run on it, which moves the cutover to the fallback window. | Owner |
| Tue 22 – Wed 23 Dec | Close the gateway gates G1–G4 below. Rehearsal on Contabo up to, not including, any IBKR login. | Codex builds, Claude reviews |
| Wed 23 Dec evening | **Go / no-go** against the checklist below. | Owner decides |
| Thu 24 Dec after ~18:00 | Pre-window: lower the DNS TTL (approved change, old records written down), verify the off-site backup copy, take a fresh dump and record exact row counts, kill switch on, autopilot off. | Owner, Claude |
| Sat 26 Dec | **Cutover**, runbook steps 1–9. Ends with execution disabled and kill switch on. | Owner with phone for 2FA |
| Sun 27 Dec | Rollback window and post-move checks. If anything fails to match, roll back and restart the Hetzner gateway (owner approves 2FA) before Monday. | Owner |
| Mon 28 Dec 14:30 | Market opens. Contabo trading is **still disabled** unless a separate activation approval was given and its checks passed. | — |

## Go / no-go checklist (all must be true by Wednesday 23 Dec evening)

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

Any unchecked item is a **no-go**: stay on Hetzner and use the fallback window.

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
- Delete anything on Hetzner. It stays stopped but intact until the owner decides.

## Evidence to record

Commit SHA and image digests used, exact row counts before/after, restore exit code,
checksum of the dump, the verified destination list and who verified it, timestamps of
each runbook step, and the go/no-go results. No account numbers, identifiers or secrets.
