# Migration work plan — Option A (full cutover once every requirement is verified)

Owner decision 2026-12-19: **Option A.** Hetzner stays production and operational until
Contabo passes every readiness check; the owner then approves the cutover from an evidence
pack. No date is promised; the evidence sets the date. Nothing here authorises a gateway
login, enabling execution, DNS changes, or stopping Hetzner. The startup lock stays.

This file is the coordination channel between Codex, Claude and the owner (the repo, not
chat, is the source of truth). Each PR names its item number below.

## Owner decisions recorded 2026-12-19

- **D1 — P1 approved.** The pinned gateway image may be run **once, in a disposable offline
  lab**, with **dummy credentials, no external connectivity and DNS capture enabled**, solely to
  learn which names the Java process resolves. Not approved: any real credentials, any route
  out, any use on a production host, or a lab run that keeps the vendor process alive beyond
  the capture. It runs in CI or a disposable guest (the review sandbox has no Docker daemon).
- **D2 — P2 Option 2.** **Fail closed, manual start after any reboot.** Nothing automatic may
  start the gateway. The startup-bypass inventory below is the acceptance list for G4.
- **D3 — G2 starts with the primary destination only**: `cdc1.ibllc.com` → `8.17.22.31`,
  TCP 4000 and 4001, **after** its address and the account region are independently
  verified. The heartbeat/backup addresses (`64.190.197.40`, `103.38.91.3`) stay **disabled**
  until each is verified separately. Verification evidence: the gateway's own `Peer=` setting on
  Hetzner, IBKR's published host/port information (owner), and the same name resolved from
  Contabo and a third vantage point.
- **D4 — Scope and approvals.** Hetzner stays operational; broker-side protective stops are
  preserved; Contabo execution stays disabled. The owner's **separate** approvals are still
  required for the production cutover and for trading activation.

## Startup-bypass inventory (acceptance list for G4 under D2)

Under fail-closed manual start, "nothing automatic can start the gateway" must be *demonstrated*,
not assumed. Found by reading the repository on 2026-12-19:

| # | Vector | Finding | Control |
|---|---|---|---|
| 1 | Docker restart policy | The documented Hetzner start command and `replace_ibkr_gateway.sh` use `--restart unless-stopped`: Docker would start the gateway after a daemon restart or reboot with no check. | Contabo gateway is created with `--restart no` only. `replace_ibkr_gateway.sh` and the README now refuse or warn on a manual-start host. `docker-compose.coolify.ibkr.yml` already has `restart: "no"` and a test asserts it |
| 2 | Gateway watchdog | `ibkr_watchdog.sh` runs `docker start` / `docker restart`; the runbook's Phase 5 told the operator to install it on the new host. | Watchdog exits doing nothing and its installer refuses when `/etc/olbos/gateway-manual-start` exists (tests added). Runbook Phase 5 updated |
| 3 | Coolify | A Coolify-managed gateway resource can be redeployed, restarted or restarted after a server reboot, and Coolify may add a restart policy to non-raw Compose. Raw mode is "not a guarantee for this installed version". | Verify on the real host after any Coolify deploy: `docker inspect -f '{{.HostConfig.RestartPolicy.Name}}'` is `no`. Design item for Codex: Coolify must not own the vendor container. The vendor process must be started by the reviewed script that verifies the policy first, never by a Compose profile |
| 4 | systemd | `ops46_lab_units` and `ops46_guest` unit templates exist. | `systemctl list-unit-files | grep -i ops46` must show none enabled on Contabo; the templates stay locked |
| 5 | cron / `@reboot` | Any `@reboot` or watchdog cron entry. | Read-only check of `crontab -l` and `/etc/cron.d` for `gateway`/`ibkr`; only the backup cron and its prune job are expected |
| 6 | Namespace order | Docker creates the container's network namespace when the container starts; a policy cannot exist in it earlier. | Start an idle namespace-holding container first, install and verify the policy inside it, then start the vendor process into that namespace. This is Codex's G4 design; the lab already exercises the idle-holder pattern |
| 7 | **Two sessions** | Hetzner's gateway runs with `EXISTING_SESSION_DETECTED_ACTION=primaryoverride`: if it restarts while Contabo is live it **takes the paper session from Contabo**. | At cutover, stop Hetzner's gateway **and** `docker update --restart=no ibkr-gateway` **and** disable the Hetzner watchdog cron (runbook Phase 1 updated). Contabo uses `secondary` |
| 8 | Manual start script | The only way to start the gateway on Contabo. | One reviewed script (Codex, item 3) that refuses unless the policy fingerprint matches and the namespace holder is healthy; it is the only code allowed to start the vendor process. Needs a test that it refuses on drift |

Verification commands for the owner, once the hosts are in the final state (read-only):

```bash
# Contabo
ls -l /etc/olbos/gateway-manual-start
docker ps -a --format '{{.Names}} {{.Status}}' | grep -i gateway || echo "no gateway container"
docker inspect -f '{{.Name}} restart={{.HostConfig.RestartPolicy.Name}}' $(docker ps -aq) 2>/dev/null | grep -i -E 'gateway|ibkr'
systemctl list-unit-files 2>/dev/null | grep -i ops46 || echo "no ops46 units"
crontab -l 2>/dev/null | grep -i -E 'gateway|ibkr' || echo "no gateway cron (user)"
grep -ril -E 'gateway|ibkr' /etc/cron.d /etc/cron.* 2>/dev/null || echo "no gateway cron (system)"
# Hetzner, at cutover only
docker inspect -f 'restart={{.HostConfig.RestartPolicy.Name}}' ibkr-gateway
crontab -l | grep ibkr_watchdog || echo "watchdog disabled"
```

## Split of work (no duplication)

**Codex builds** everything that changes `deploy/contabo/ibkr_*`, the Compose files and the
backend integration. **Claude reviews** each PR independently at its exact head, and writes
documentation, rehearsal evidence templates, the operator sheet and the rollback drill.
**The owner** verifies external facts and gives the approvals.

| # | Item | Builds | Depends on | Deliverable / evidence required |
|---|---|---|---|---|
| 1 | **G2** verified destination allowlist | Claude drafts, owner verifies | `Peer=` check on Hetzner; IBKR's published host/port list | Primary destination only (D3), in the reviewed format (`hostname` + `ipv4`, ports 4000/4001 only), with the source of each address and who verified it. Backup addresses stay disabled until each is verified |
| 2 | **G3** DNS | Codex | 1 | Names the gateway resolves, **learned offline** (see proposal) not by trial on the real network; fixed host mappings from the allowlist; a lab run showing the gateway needs no other name or fails closed |
| 3 | **G4** firewall enforcement, startup order, manual start (D2) | Codex | 1, 2 | Policy installed and verified before the vendor process on the real host; the single manual-start script refuses on any drift; every row of the startup-bypass inventory shown closed on the real host. No reboot-persistence proof is needed under D2 |
| 4 | **B1/B2** private backend ↔ gateway path | Codex | 3 | Compose broker network and host bridge identity rules wired into the production candidate; TCP 4004 only, backend → gateway; packet tests (allowed/denied) on the real host |
| 5 | **B3** read-only brokerage integration and reconciliation | Codex | 4 | Launcher with no DB writes and no global scheduler; exact paper-account check; fresh positions and open orders read-only; comparison against the recorded Hetzner state; no cancel, no order placement. **Requirement R1 (P0, a precondition for any Contabo backend with broker access):** zero broker writes — place, cancel, modify, close, flatten — by *any* caller (scheduler, human API routes, emergency and kill-switch paths) before the activation approval, enforced at the lowest broker layer and proven by behavioural tests against a recording fake. Specification and acceptance tests: `R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md` |
| 6 | Final isolated app and DB rehearsal | Codex runs, Claude reviews | 1–5 landed | Same commit and image digests the cutover will use, latest dump, Alembic head equal, exit 0, exact row counts equal, execution mode persisted as Manual (the kill switch is never used), **no IBKR login** |
| 7 | Cutover and rollback readiness | Claude writes the operator sheet, owner rehearses rollback | 1–6 | Command-by-command sheet with expected outputs and stop conditions; timed rollback drill to the Hetzner gateway with 2FA; evidence pack |

## Proposals (decided — see D1 and D2 above)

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
