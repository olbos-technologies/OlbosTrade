# Operational firewall integration, quarantine lifecycle and the path to the Gateway — PLAN (2026-12-21)

Status: a plan for review. It builds nothing, installs nothing, and changes no lock. Every tool named below ships disabled and needs the owner's separate approval, as the existing ones do.
The existing Contabo VPS is shared with Coolify; the owner has accepted that plane. Nothing here starts the Gateway, touches Hetzner, the production database or trading.

## Where things stand (all on `main` at `6119e19d`, CI green)

| Piece | State |
|---|---|
| Host guard, L2 table, namespace table, atomic replace with snapshot and confirmed rollback (`firewall_apply.py`) | merged, **disabled**, tested against real nft in a throwaway namespace |
| `br_netfilter` compatibility candidate (owned `DOCKER-USER` child chain, inet permits) | merged as an **offline renderer**, packet-proven only in a disposable Docker 28 lab |
| Pre-attachment quarantine (two nft tables, unconditional drops before every permit) | merged as an **offline renderer**, lab-proven; no install, no release |
| Exact filter-layout verifier (`ibkr_bridge_layout.py`) | merged, pure, lab-proven for install, drift and rollback |
| Gateway start tool, its seed receipt, the cutover gate, the management exception | merged; start and apply are **disabled**, the exception is enabled but needs the owner's file |
| Host reality (owner evidence, 2026-12-20) | both empty networks created; `br_netfilter` loaded; `bridge-nf-call-*` = 1; `g4_host_netfacts` = `BLOCKED` |

## The ordering the lab fixed

1. **Quarantine first.** Both bridges must be empty when the quarantine is installed (the lab asserts it), and it must be present before anything attaches. A drop in the quarantine cannot be overridden by any later accept in the other tables or by the `DOCKER-USER` ACCEPT.
2. The inert holder starts (the procedure in `HOLDER_START_PROCEDURE.md`), still quarantined.
3. The backend attaches. Quarantined, it can reach nothing, so it can start before any permit exists; this is the resolution of the backend-versus-firewall circularity, and it replaces the withdrawn backend-first sequence.
4. The live inventory exists (veth, MAC, IP, endpoint ids). The firewall plan is computed from it: host guard, L2 table, namespace table **and** the compatibility chain, with the filter-layout baseline read first.
5. The owner reviews the plan digest and approves with a short-lived activation file. The apply installs everything (default-deny layers before permits), verifies every fingerprint and the filter layout, and rolls back only owned state on any difference.
6. The quarantine is **released** only after step 5 verified, and only by a separate approved act (below). Until then the path stays closed.
7. The Gateway start tool's own gate then runs; nothing in this plan changes its lock.

## Work items, in the order I propose to build them (each a separate reviewed PR, each shipped disabled)

**A. Quarantine lifecycle tool** (`quarantine_apply.py`). `status` (read-only: which of the two tables exist, their fingerprint against the rendered one), `install` and `release`.
- `install`: refuses unless both dedicated networks exist and have **no members**, replaces only the two quarantine tables in one `nft` transaction (the declare/delete/redefine pattern the renderer already uses), reads them back and requires the exact fingerprint, restores the previous state of those two tables on any difference, and never touches another table.
- `release`: refuses unless the guard fingerprints equal the approved ones, the filter layout verifies against the owner-recorded baseline, the holder and backend identities equal the plan, the Gateway is `created` (never started), and an owner activation file bound to that verified state is present and fresh. It deletes only the two quarantine tables and verifies they are gone.
- Disabled by a constant like the other tools; `install` is the only action that adds protection, so a reviewed change may enable it first and `release` last.

**B. Compatibility layer in `firewall_apply.py`.** Extend the plan with the filter baseline, the canonical owned chain (scratch render) and the hook; the apply installs them after the nft layers and verifies with `ibkr_bridge_layout`; rollback removes only the owned chain and its single hook, and verifies exact restoration. The plan digest binds all of it, so the owner's confirmation covers the iptables part too.

**C. Gate and holder-procedure checks.** The startup gate gains read-only checks: while the Gateway is `created`, the quarantine is present **or** every guard verifies; and the holder procedure gains a step before the holder is created that refuses unless `quarantine_apply.py status` reports installed. A reboot clears every nft table and the iptables rules, so after a reboot the path is closed (fail closed) and the quarantine must be re-installed before anything attaches.

**D. Rehearsal harness.** A disposable-database run of steps 1 to 6 with a synthetic Gateway (no vendor image, no credentials) to prove the sequence end to end, including a Docker restart and a simulated reboot. Only after that is a paper-Gateway session with the owner's 2FA considered, under the existing read-only reconciliation and attestation gates.

## Decisions for the owner

1. **`DOCKER-USER` accept and UFW.** The permit is an ACCEPT in `DOCKER-USER`, which skips UFW's forward chains for that one flow (TCP 4004, backend to Gateway, the exact veths and /32s). Is that acceptable on this host?
2. **A quiet window for the apply.** The filter-layout verifier compares the whole filter ruleset, so a Coolify deployment between the baseline and the check makes it refuse. That fails closed, but the apply should run when no deployment is running. Acceptable?
3. **Boot behaviour.** The tables and rules vanish at reboot, so the path closes by itself. Do you want a boot-time unit that re-installs **only the quarantine** (a protective default-deny, no permits), or do you prefer no automatic firewall action at boot and a manual install every time?
4. **Rehearsal host.** The rehearsal in item D needs a disposable database, not production storage. Do you want it on this VPS (a separate project and networks) or on a throwaway VM?

## What this plan does not claim

The labs ran on GitHub-hosted Docker 28, not Docker 29.10 on this host. They cover a source-IP spoof, not a MAC or ARP attack, IPv6, a Docker restart or a reboot, nor the real UFW. Those belong to item D and remain open. Nothing here is proof that traffic will pass on the real host.
