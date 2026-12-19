# Gateway readiness check — what is and is not ready for a Contabo cutover

Written 2026-12-19 for the owner's go/no-go. Read-only review of `main` at `0d82fed9`
and the OPS-4/OPS-5 documents. **Not an approval.** Hetzner stays authoritative; Contabo
trading stays disabled; the gateway startup lock is untouched.

## Verified ready (CI or lab evidence, no real-host claim)

| Item | Evidence |
|---|---|
| Database restore proof | Rehearsals at Alembic 0046 and 0049: exit 0, exact row counts equal (`REHEARSAL_2026-12-15.md`, `COMMISSIONING_EVIDENCE_2026-12-16.md`) |
| Contabo production resource, network isolation, DB image pinned | Coolify app on an internal-only bridge, DB digest pinned, 0 tables, no published ports |
| Gateway image | 10.50.1l pinned in `docker-compose.coolify.ibkr.yml` (#330) |
| Namespace default-deny policy, related ICMP, exact 4004 API path, DNS containment after a real Docker restart | #328 and #329 (merged); lab output verified in CI logs |
| Synthetic guard/supervisor containment (SIGTERM and SIGKILL), endpoint identity/MAC drift rejection | OPS-4.6 labs in CI |

All of the above is **lab** evidence: synthetic namespaces, an idle probe container, hosted CI runners.

## Not ready — and what the repo itself says about each

| # | Requirement | State on `main` |
|---|---|---|
| G2 | Verified IBKR destination list and region | Draft only. The Hetzner gateway is connected to `8.17.22.31` ports 4000/4001, which is `cdc1.ibllc.com` (and also `ndc1-hb1`). The validator accepts only the reviewed `ndc1`/`cdc1` hostnames. **Owner verification against IBKR's published host/port information is still pending.** |
| G3 | DNS | DNS is fully blocked in the namespace. `static_hosts` can derive fixed mappings, but no real gateway start has ever been observed to learn every name it resolves. The first real attempt on Contabo would have to run under capture, and any unlisted name fails closed. |
| G4 | Policy installed before the vendor process, surviving restart and reboot | `OPS46_BOOT_ORDER.md`: *"design-only, not installable … No gateway start command is provided."* Real VM reboot acceptance *"remains a release blocker"*; the reviewed guest image/driver *"is not currently provisioned"*. The persistent unit templates are locked and not connected to the executables. |
| B1 | Backend to gateway attachment on Contabo | `docker-compose.coolify.prod.yml` hard-codes `EXECUTION_ENABLED: "false"`, `IBKR_HOST: "127.0.0.1"`, `IBKR_PORT: "1"`, an empty `BROKER_ENCRYPTION_KEY`, one internal bridge, no broker network. `OPS45_BACKEND.md`: the read-only adapter is *"a locked diagnostic adapter candidate, not an operational integration"* with *"no new runnable Compose profile or production factory selection"*, and a separate launcher *"with no DB writes or global scheduler"* is still to be designed. |
| B2 | Host firewall on the bridges | `OPS46_NETWORK.md`: the endpoint binding builder *"is not wired into production"*; the supplied builder *"is a design artifact, not installed firewall"*. |
| B3 | Real read-only login proof and independent review of the final change set | Not started. |

**Reading B1 plainly:** as committed, the Contabo backend cannot reach any gateway. Runbook
steps 5–7 (Contabo gateway read-only, reconciliation, backend attached to the broker
network) need an activation-grade integration that is not in the repository yet. G4 and B1/B2
are multi-day engineering plus a reviewed VM reboot test; they cannot honestly be verified
closed by a Saturday go/no-go.

## Decision for the owner

**A. Full cutover when B1–B3 and G2–G4 are proven.** Hetzner keeps running as production in
the meantime. Date set by the engineering, not the calendar. Safest.

**B. "Dark move" this weekend, gateway handover later.** Move database, application and DNS to
Contabo with the broker **disconnected** and execution disabled; stop Hetzner's backend and
gateway, keep Hetzner intact. This matches "trading disabled on Contabo until separately
approved", and needs none of G2–G4/B1/B2 because no gateway runs on Contabo. Costs and risks the
owner must accept explicitly:
- The app has **no broker connection** until the later gateway phase (days or longer). No
  reconciliation, no position monitoring, no new entries, no app-managed exits.
- Protective stops already resting **at IBKR** keep working without the app; any position
  without one would be unprotected. Every position must have a resting stop confirmed in the
  IBKR app before the move.
- Hetzner's gateway being stopped means one more 2FA login later, at the gateway phase.
- Paper account only. Rollback to Hetzner stays possible while it is intact.

**C. Cut over with waivers for G2–G4/B1/B2.** Not recommended, and not something the
assistant can approve. It would run a broker-connected gateway on a host whose network
containment has only lab evidence, and the missing backend integration still has to be
written. Needs the owner's explicit written waiver of each named item.

## What continues now, regardless of choice

1. Owner verifies the draft destination list (G2) against IBKR's published information.
2. Codex: G3 capture plan, G4/B1/B2 design and review; Claude reviews each PR.
3. Final backup and restore rehearsal on Contabo at the current Alembic head (no login).
4. Operator sheet for the chosen option, for the owner's approval before anything is stopped.
