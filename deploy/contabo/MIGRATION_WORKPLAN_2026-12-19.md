# Migration work plan — Option A (full cutover once every requirement is verified)

Owner decision 2026-12-19: **Option A.** Hetzner stays production and operational until
Contabo passes every readiness check; the owner then approves the cutover from an evidence
pack. No date is promised; the evidence sets the date. Nothing here authorises a gateway
login, enabling execution, DNS changes, or stopping Hetzner. The startup lock stays.

This file is the coordination channel between Codex, Claude and the owner (the repo, not
chat, is the source of truth). Each PR names its item number below.

## Split of work (no duplication)

**Codex builds** everything that changes `deploy/contabo/ibkr_*`, the Compose files and the
backend integration. **Claude reviews** each PR independently at its exact head, and writes
documentation, rehearsal evidence templates, the operator sheet and the rollback drill.
**The owner** verifies external facts and gives the approvals.

| # | Item | Builds | Depends on | Deliverable / evidence required |
|---|---|---|---|---|
| 1 | **G2** verified destination allowlist | Claude drafts, owner verifies | `Peer=` check on Hetzner; IBKR's published host/port list | Destination JSON in the reviewed format (`hostname` + `ipv4`, ports 4000/4001 only), with the source of each address and who verified it. Draft below |
| 2 | **G3** DNS | Codex | 1 | Names the gateway resolves, **learned offline** (see proposal) not by trial on the real network; fixed host mappings from the allowlist; a lab run showing the gateway needs no other name or fails closed |
| 3 | **G4** firewall enforcement, startup order, reboot | Codex | 1, 2 | Policy installed before the vendor process on the real host and the gateway refuses to start without it. Reboot behaviour per the owner's choice below, with evidence |
| 4 | **B1/B2** private backend ↔ gateway path | Codex | 3 | Compose broker network and host bridge identity rules wired into the production candidate; TCP 4004 only, backend → gateway; packet tests (allowed/denied) on the real host |
| 5 | **B3** read-only brokerage integration and reconciliation | Codex | 4 | Launcher with no DB writes and no global scheduler; exact paper-account check; fresh positions and open orders read-only; comparison against the recorded Hetzner state; no cancel, no order placement |
| 6 | Final isolated app and DB rehearsal | Codex runs, Claude reviews | 1–5 landed | Same commit and image digests the cutover will use, latest dump, Alembic head equal, exit 0, exact row counts equal, kill switch persisted as engaged, **no IBKR login** |
| 7 | Cutover and rollback readiness | Claude writes the operator sheet, owner rehearses rollback | 1–6 | Command-by-command sheet with expected outputs and stop conditions; timed rollback drill to the Hetzner gateway with 2FA; evidence pack |

## Proposals needing the owner's decision

**P1 — learning the gateway's DNS names offline (item 2).** Run the pinned vendor image once
in the isolated lab namespace with **dummy credentials and no route out**, behind a DNS sink
that records queries. No IBKR account is involved and nothing reaches the internet; the
purpose is only to see which names the Java process asks for. Needs the owner's approval
because it runs vendor code, which the lock currently forbids. If the process asks for nothing
before credentials are accepted, we fall back to a first real attempt on Contabo under
capture, limited to one or two tries.

**P2 — reboot posture (item 3).** Real reboot persistence needs a disposable VM test that is
not provisioned. A smaller, honest alternative: **fail closed on reboot.** Nothing about the
gateway is enabled at boot; after any reboot it stays down until the operator reinstalls the
policy and starts it with a single reviewed script that refuses to start the gateway unless
the policy is verified. This removes the need to prove persistence and keeps the gateway off
the network by default. The owner chooses: *prove persistence* (more engineering) or *accept
manual start after reboot*.

## G2 draft (not verified — owner approval pending)

The Hetzner gateway is connected to `8.17.22.31` on ports 4000 and 4001. Forward lookups from
the Hetzner host on 2026-12-19: `cdc1.ibllc.com` and `ndc1-hb1.ibllc.com` → `8.17.22.31`;
`ndc1.ibllc.com` and `cdc1-hb1.ibllc.com` → `64.190.197.40`; both `-hb2` names →
`103.38.91.3`. No reverse record exists. Assuming Central (**to be confirmed** by the gateway's
`Peer=` setting and IBKR's published information):

```json
[
  {"hostname": "cdc1.ibllc.com",     "ipv4": "8.17.22.31"},
  {"hostname": "cdc1-hb1.ibllc.com", "ipv4": "64.190.197.40"},
  {"hostname": "cdc1-hb2.ibllc.com", "ipv4": "103.38.91.3"}
]
```

Owner decides whether to allow the two heartbeat addresses or only the primary (tighter, but
no failover). The location of `103.38.91.3` has not been checked.

## Evidence pack for the final approval

Each gate gets a link to the merged PR, the CI log lines or real-host command output that
prove it (no secrets, no account numbers), and the reviewer's note: G2 verified list; G3 names
and the lab capture; G4 policy-before-vendor and reboot evidence; B1/B2 packet tests on the
real host; B3 read-only reconciliation output; final rehearsal counts, exit code and
checksums; the operator sheet; rollback drill timing; Contabo reply or the owner's written
acceptance; the stop-coverage confirmation from the IBKR app; the owner's approval.

## Rules of engagement

- One PR per item, small, with its item number in the title. Claude reviews at the exact head
  and reports findings; the owner merges.
- No item may weaken a rule to meet a date. If something cannot be proven, say so early.
- Hetzner is not touched, other than read-only checks, until the cutover is approved.
- Shared resources (Coolify apps, volumes, host firewall) are changed only after the owner
  approves the specific change and Codex and Claude have agreed who makes it.
