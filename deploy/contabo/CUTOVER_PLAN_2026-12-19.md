# Contabo cutover plan — target Saturday 19 December 2026 (Tulsa time)

Status: **PLAN, not an approval.** Hetzner stays production until every gate below
is green and the owner separately approves the cutover. Nothing here authorises
login to IBKR from Contabo, enabling execution, a DNS change or stopping Hetzner.
The procedure itself is `docs/MIGRATE_HETZNER_TO_CONTABO.md` (amended single paper
account handover); this file is the calendar and the go/no-go.

Written 2026-12-19, revised twice the same day. Owner decision: *complete the migration
on Saturday 19 Dec (Tulsa time) with trading disabled on Contabo until separately
approved, and retire Hetzner, but only after the gateway network gates pass review.*
All local times below are Tulsa (CST, UTC−6); UTC in brackets. "Retire" means
**stopped and kept intact for one to two trading weeks**, then cancelled; it is not
deleted at cutover, so rollback stays possible. If the gates are not green in time the
window moves to the fallback; the gates are not waived.

## Windows

**Primary: Saturday 19 Dec, evening cutover.** The market is closed until Monday 21 Dec
08:30 Tulsa (14:30 UTC), so a cutover that starts Saturday evening leaves all of Sunday
as rollback and verification buffer.

**Hard cut-offs.** Saturday 16:00 (22:00 UTC) is the go/no-go. Starting the cutover
later than Saturday 20:00 (02:00 UTC Sunday) is a no-go for that day. The **second
attempt** is Sunday 20 Dec: go/no-go 07:00, cutover start no later than 08:00 Tulsa
(14:00 UTC), leaving the afternoon and night to roll back.

**Fallbacks after that.** The Christmas weekend: US markets are closed all day Friday
25 Dec and close early on Thursday 24 Dec (13:00 ET), so the window runs from Thursday
~12:00 Tulsa to Monday 28 Dec 08:30 Tulsa; cutover Saturday 26 Dec, go/no-go Wednesday
23 Dec. Then 2–3 Jan 2027 (Friday 1 Jan is a market holiday). Hetzner keeps running
throughout; waiting costs time only.

## Calendar

| When (Tulsa) [UTC] | What | Who |
|---|---|---|
| Fri 18 Dec evening | **Decisions tonight:** merge reviewed PRs (#329 done); is the server trusted? Contabo's reply to the incident, the four account checks (password, API credentials, VNC, reply). If integrity is uncertain, a clean VPS is the safer destination and Saturday is off (see below). Verify the IBKR paper account's US server region; run the read-only connection capture on Hetzner and propose the destination list (G2). Hetzner cleanup. | Owner, Claude |
| Sat 19 Dec morning [12:00–18:00 UTC] | **Finish gateway enforcement** (G3 DNS evidence, G4 startup order and persistence) and the isolated runtime verification. Independent review of each PR as it lands. | Codex builds, Claude reviews |
| Sat 19 Dec afternoon, to 16:00 [18:00–22:00 UTC] | Final backup and restore rehearsal on Contabo at the current Alembic head, no IBKR login. Verify every position and its protective stop at IBKR. Execution mode set to Manual (**not** the kill switch: it cancels protective stops and flattens positions). Fresh dump and exact row counts. | Owner, Claude |
| Sat 19 Dec 16:00 [22:00 UTC] | **Go / no-go** against the checklist below. Any unchecked item is a no-go. | Owner decides |
| Sat 19 Dec evening [from 23:00 UTC] | **Cutover**, runbook steps 1–9: freeze, stop Hetzner backend then gateway, final dump and restore, Contabo gateway read-only with 2FA, reconciliation, backend with execution disabled, validation, DNS. Ends with execution disabled and the mode Manual. | Owner with phone for 2FA |
| Sun 20 Dec | Rollback window and post-move checks. If anything fails to match, roll back and restart the Hetzner gateway (owner approves 2FA) before Monday. | Owner |
| Mon 21 Dec 08:30 [14:30 UTC] | Market opens. Contabo trading is **still disabled** unless a separate activation approval was given and its checks passed. Hetzner stopped, intact. | — |
| Week of 21 Dec | Hetzner stays stopped, intact. Watch Contabo for a full trading week; activation approval is separate. | Owner |
| After ≥1 clean week | Cancel Hetzner (owner's call). | Owner |

**DNS TTL.** The runbook asks for a lowered TTL at least 24 h ahead, which Friday night
cannot give. `trade.olbos.us` is behind the Cloudflare proxy, whose records use an
automatic short TTL, so this is expected to be a non-issue; confirm it before the
window and record the old records.

**A clean VPS.** If Contabo's integrity stays uncertain, the destination is a fresh VPS.
Provisioning, hardening, restoring and re-proving the gateway rules on a new host
cannot be completed safely by Saturday evening; use the Sunday attempt only if all of
it is done by Sunday 07:00, otherwise the Christmas weekend.

## Owner server-integrity review (2026-12-19)

The owner reviewed the historical SSH logins on the Contabo server and recognised them
as their own activity and that of their authorised AI development agents; observed no
unauthorised activity, unexpected SSH keys, unknown privileged accounts, or evidence of
data modification or loss; and confirmed the server now uses SSH key-only authentication
(password authentication disabled) with only ports 22, 80 and 443 reachable externally.
The owner directed engineering to continue without waiting for Contabo's reply.

Scope, recorded so nobody reads more into it than it says: this is a review of what is
visible **inside the operating system**. It cannot see provider-side or hypervisor-level
events, and Contabo has not yet answered the incident questions (including why the
filesystem dates from 17 Oct while first boot is 22 Nov). Whether this is sufficient for
cutover is the owner's call at the go/no-go; it is not a substitute for the provider's
answers, and a clean VPS remains the safer destination if either doubt grows.

## Readiness findings (see `GATEWAY_READINESS_2026-12-19.md`)

The repository's own documents list gateway items still open beyond G2–G4: the backend
has no committed path to a gateway on Contabo, and boot persistence and a real reboot test
are stated release blockers. A same-day cutover is therefore only possible as a "dark move"
(broker disconnected, execution disabled); a broker-connected cutover waits for those items.

## Go / no-go checklist (all must be true by Saturday 19 Dec 16:00 Tulsa)

**Server trust**
- [ ] Contabo replied to the incident report, or the owner has accepted the residual risk in writing, or a fresh VPS is in use.
- [ ] Owner completed: account password change, API credentials check, VNC password/disable.
- [ ] SSH hardening, ufw (22/80/443 only) and Coolify settings re-verified from Hetzner as the outside vantage point.

**Precondition P0 — broker mutation safeguards**
- [ ] **R1** implemented, tested (recording fake, every mutating method and caller) and independently reviewed: zero broker writes on Contabo before the activation approval (`R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md`). No Contabo backend may reach a broker until this is ticked.

**Gateway network gates (offline evidence exists only for the lab; each needs real-host evidence)**
- [x] **G1** PR #329 reviewed, marked ready and merged (merge `0d82fed9`, 2026-12-19) (related-ICMP rule, exact 4004 diagnostic API path, namespace restart containment). Claude review: no material findings, 2026-12-19.
- [ ] **G2** Real IBKR destination addresses and account region chosen and **independently verified** by the owner (not inferred from DNS), with TTL/expiry noted. The lab uses the placeholder 8.8.8.8.
- [ ] **G3** DNS decision: fixed host mappings cover every name the gateway needs, tested with a real gateway start that does **not** log in, or an approved alternative. DNS is fully blocked in the namespace policy.
- [ ] **G4** Policy installed and verified **before** the vendor process starts, on the real host, through the single manual-start script; fail-closed after reboot (owner decision D2) with every row of the startup-bypass inventory in `MIGRATION_WORKPLAN_2026-12-19.md` shown closed.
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
