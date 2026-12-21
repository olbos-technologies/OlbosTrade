# Operational firewall integration, quarantine lifecycle and the path to the Gateway — PLAN (2026-12-21)

Status: a plan, revised after the independent review of 2026-12-21 and the owner's acceptance of the four recommended design decisions (recorded below). It installs nothing and changes no lock. Every tool named below ships disabled and needs the owner's separate approval, as the existing ones do.
The existing Contabo VPS is shared with Coolify; the owner has accepted that plane. Nothing here starts the Gateway, touches Hetzner, the production database or trading.

## Where things stand (all on `main` at `6119e19d`, CI green)

| Piece | State |
|---|---|
| Host guard, L2 table, namespace table, atomic replace with snapshot and confirmed rollback (`firewall_apply.py`) | merged, **disabled**, tested against real nft in a throwaway namespace |
| `br_netfilter` compatibility candidate (owned `DOCKER-USER` child chain, inet permits) | merged as an **offline renderer**, packet-proven only in a disposable Docker 28 lab |
| Pre-attachment quarantine (two nft tables, unconditional drops before every permit) | merged as an **offline renderer**, lab-proven; no install, no release |
| Exact filter-layout verifier (`ibkr_bridge_layout.py`) | merged, pure, lab-proven for install, drift and rollback |
| Gateway start tool, its seed receipt, the cutover gate, the management exception | merged; start and apply are **disabled**; the exception is enabled in code and the owner's live inventory of the four management peers passed (#375's drafting steps), but the audit still lists manual checks nobody has verified, and no approval file is installed yet |
| Host reality (owner evidence, 2026-12-20) | both empty networks created; `br_netfilter` loaded; `bridge-nf-call-*` = 1; `g4_host_netfacts` = `BLOCKED` |

## The ordering the lab fixed

1. **Quarantine first.** Both bridges must be empty when the quarantine is installed (the lab asserts it), and it must be present before anything attaches. A drop in the quarantine cannot be overridden by any later accept in the other tables or by the `DOCKER-USER` ACCEPT.
2. The inert holder starts (the procedure in `HOLDER_START_PROCEDURE.md`), still quarantined.
3. The backend attaches. Quarantined, it can reach nothing, so it can start before any permit exists; this is the resolution of the backend-versus-firewall circularity, and it replaces the withdrawn backend-first sequence.
4. The live inventory exists (veth, MAC, IP, endpoint ids). The firewall plan is computed from it: host guard, L2 table, namespace table **and** the compatibility chain, with the filter-layout baseline read first.
5. The owner reviews the plan digest and approves with a short-lived activation file. The apply installs everything (default-deny layers before permits), verifies every fingerprint and the filter layout, and rolls back only owned state on any difference.
6. The quarantine is **released** only by a separate approved act, and that act revalidates everything immediately before and again immediately after (see item A). Until then the path stays closed.
7. The Gateway start tool's own gate then runs; nothing in this plan changes its lock.

**Containment is positively proven, never assumed.** Neither `ICC=false` nor the `FORWARD` policy is relied on (the owner's host showed `br_netfilter` loaded, and a lab showed ICC alone does not isolate once the bridge filter is active). A reboot or a Docker restart removes every nft table and iptables rule; that must **not** be read as "the path closes by itself": with the quarantine and the guards gone, an endpoint that attached would be unguarded. So the rule is: nothing may attach to either dedicated bridge unless the quarantine is verified present at that moment. Concretely: the holder, the Gateway and the backend's broker interface are created only by the reviewed procedure with restart policy `no` (no autostart), Coolify has no reason to attach to these external networks and the network-membership checks refuse any member the plan does not name, and the boot-time unit below puts the quarantine in place before Docker can start anything. The two dedicated broker bridges are distinct from the backend's ordinary application networks: the quarantine, the guards and the compatibility chain are scoped to the bridge names `olbosibkr0` and `olbosibkr1` only, and nothing here restricts or inspects the backend's other networks.

## Work items, in the order I propose to build them (each a separate reviewed PR, each shipped disabled)

**A. Quarantine lifecycle tool** (`quarantine_apply.py`). `status` (read-only: which of the two tables exist, their fingerprint against the rendered one, the members of both networks), `install` and `release`. `install` and `release` ship **disabled** and are enabled only after a separately reviewed execution-controls change, exactly like `firewall_apply.py`; `status` is always available. It touches only the two quarantine tables.
- `install`: needs both dedicated networks. It replaces the two tables in one `nft` transaction (the declare/delete/redefine pattern), reads them back and requires the exact fingerprint. **Installing only ever adds protection, so it is allowed with endpoints already attached** (that is the emergency case). A failure never leaves less protection than before: if the transaction is rejected nothing changed; if the read-back differs or is ambiguous the tool re-applies once and, if still not exact, reports `containment_unverified` and says to treat the bridges as unprotected; it never "rolls back" to an absent quarantine while any endpoint is attached. Restoring the previous state is done only when both networks have no members.
- `release`: revalidates, **immediately before** deleting anything: the host and namespace guard fingerprints equal the owner's approved ones, the filter layout verifies against the recorded baseline (`ibkr_bridge_layout`), the holder and backend identities equal the plan, the Gateway is `created` and has never started, the backend's broker writes and execution are off with the manual-start marker present, and an owner activation file bound to that verified state is fresh and read again at the last moment. It then deletes only the two quarantine tables in one transaction and revalidates **immediately after**: every item above again, and that the tables are gone. **Any failed or ambiguous read, any drift, or any error after the first change re-installs the quarantine** (re-establishing containment is the same transaction as `install`), reports `release_reverted` (or `containment_unverified` if even that cannot be confirmed), and leaves the Gateway start refused. Nothing in `release` starts a container.
- Tested with fakes for every refusal and for each partial failure (a rejected delete, a drifted guard between the two checks, an unreadable read-back, a failed re-install), and by a real-nft lab in a throwaway namespace like the firewall tool's. Residual limitation, stated rather than hidden: root and the trusted Coolify plane can change rules or attach containers between any two reads, so every check is point-in-time, and the start tool's two-pass gate narrows that window without closing it.

**B. Compatibility layer in `firewall_apply.py`.** Extend the plan with the filter baseline, the canonical owned chain (scratch render) and the hook; the apply installs them after the nft layers and verifies with `ibkr_bridge_layout`; rollback removes only the owned chain and its single hook, and verifies exact restoration. The plan digest binds all of it, so the owner's confirmation covers the iptables part too.

**C. Gate, start and holder-procedure checks, and the boot unit.** The startup gate gains read-only checks: before the Gateway is started, every guard verifies, the compatibility chain verifies, and the networks hold exactly the planned members; while any endpoint is attached and the guards do not verify, the quarantine must be present, or the gate refuses. The holder procedure gains a step before the holder is created that refuses unless `quarantine_apply.py status` reports the quarantine installed. A drift or a restart that removes protection with endpoints attached is a refusal and a request to run `install`, never a silent pass. The boot unit (decision 3) installs **only the quarantine**, ordered before `docker.service`, from the reviewed renderer; it adds no permit, starts nothing, and is itself shipped disabled until reviewed and approved.

**D. Rehearsal harness.** A disposable-database run of steps 1 to 6 with a synthetic Gateway (no vendor image, no credentials) to prove the sequence end to end, including a Docker restart and a simulated reboot. Only after that is a paper-Gateway session with the owner's 2FA considered, under the existing read-only reconciliation and attestation gates.

## Design decisions (the four recommended decisions, accepted by the owner on 2026-12-21)

The recommendations were not written out when the questions were asked; they are recorded here so the acceptance is explicit.

1. **Scoped `DOCKER-USER` accept: accepted, with conditions.** One ACCEPT in an owned child chain behind one exact hook, for TCP 4004 backend to Gateway (and the reply) on the exact veths and /32s only, bypasses UFW's forward chains for that flow. Conditions: the filter layout is read before and verified after, every negative control stays in the labs, the exception is documented in the operator sheet as an owner-confirmed firewall intent, and nothing else is accepted.
2. **A quiet window for the apply: accepted.** The apply runs with no Coolify deployment in progress; the verifier compares the whole filter ruleset and refuses on unrelated drift, which is fail-closed. The plan's integration narrows the comparison to the chains the installer touches and retries once, and still refuses on any difference there.
3. **Boot behaviour: a boot unit that installs only the quarantine** (default deny on the two bridges, before `docker.service`), no permit, no automatic firewall change beyond that. Shipped disabled; needs its own review and the owner's approval to enable.
4. **Rehearsal location: two stages.** First a disposable environment (the CI lab and a throwaway VM) with a synthetic Gateway and a disposable database, including a Docker restart and a simulated reboot. Only after that, and only with separate approval, a read-only rehearsal on this VPS in its own project and networks with a disposable database copy, never production storage.

## Still open for the owner
Nothing in this plan is approved to run. Enabling any tool (`quarantine_apply.py` install or release, the apply tool, the start tool, the boot unit) needs a separately reviewed change and the owner's approval.

## What this plan does not claim

The labs ran on GitHub-hosted Docker 28, not Docker 29.10 on this host. They cover a source-IP spoof, not a MAC or ARP attack, IPv6, a Docker restart or a reboot, nor the real UFW. Those belong to item D and remain open. Nothing here is proof that traffic will pass on the real host.
