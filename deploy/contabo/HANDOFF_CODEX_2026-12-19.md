# Handoff to Codex — OPS-4 gateway gates for the 20 Dec cutover window (fallback 26 Dec)

Follows the agent handoff protocol in `docs/MASTER_UPGRADE_PLAN.md`.

- **Milestone ID:** OPS-4 (gateway network enforcement) → cutover calendar in `deploy/contabo/CUTOVER_PLAN_2026-12-20.md`
- **Base SHA:** `76cb375758c231823b81d4d4f4910b4f7a0c5b55` (main, after #330)
- **Branch:** `claude/contabo-cutover-plan` (docs only)
- **Files changed:** this file and `CUTOVER_PLAN_2026-12-20.md`, plus a changelog fragment
- **What passed:** docs-only; changelog fragment format test
- **What was not run:** nothing executable changed
- **Migration implications:** none
- **Trading safety implications:** none. No gateway unlock, login, execution or DNS change
- **Deployment status:** Hetzner production unchanged and authoritative. Contabo trading disabled
- **Open risks:** see below
- **Next owner:** Codex (G2–G4 build), then Claude (independent review), then the owner (go/no-go)

## What changed since your last status (please re-base on it)

1. **The gateway image you pinned is retired.** IBKR stopped accepting IB Gateway 10.45.1g
   on or before 2026-12-18; the Hetzner gateway sat on a "no longer supported" dialog
   until it was replaced with **10.50.1l**. `main` now pins the linux/amd64 manifest
   `ghcr.io/gnzsnz/ib-gateway@sha256:5b91c20fcf1f4fd6374ed18e1999ac0947b0824e286425bcc8d01fe4ea6c47bf`
   (index `sha256:4fd5f2c8e79139dbb48fa8ea16592efb33fec6d803ab1e6232d765e9877f7425`)
   in `docker-compose.coolify.ibkr.yml` (PR #330). Anything of yours still referring
   to `827d7a5b…` is stale.
2. **Fresh settings volume.** The image keeps the installed gateway inside
   `/home/ibgateway/Jts`. Mounting an *old* volume over it hides the new install
   (`can't find jars folder`). The Contabo candidate already uses a new volume; keep it that way.
3. **Do not copy `IB_GATEWAY_VERSION` / `TWS_MAJOR_VRSN`** between containers; they are
   image-owned. See `deploy/hetzner/replace_ibkr_gateway.sh` for the allowlist.
4. **Failure mode to design for:** the retirement message appears **only on screen**, not in
   `docker logs`. The log shows `Login attempt: 1` / `Authenticating...` and then a
   `** no title **` dialog and nothing after. A readiness check must require
   `Login has completed` and the API port listening, not merely a running process.
5. **Owner decision (2026-12-19, revised):** move **this weekend** and retire Hetzner
   (stopped, kept intact one to two trading weeks, not deleted at cutover), **but only
   after the gateway gates G1–G4 pass independent review**. Primary window Sunday
   20 Dec with a go/no-go at about 07:00 UTC; fallback Christmas weekend (cutover
   Sat 26 Dec), then 2–3 Jan. Time is short: please prioritise G2–G4 today and send
   PR numbers as each lands. If a gate cannot be proven, say so early so the owner can
   move the window; do not weaken a rule to make the date.

## Review of #329 (Claude, 2026-12-19, head `79a40d46`)

No material safety findings. CI lab output verified: related-ICMP rule exercised through
the real rule counter (positive and empty-allowlist negative), exact 4004 diagnostic API
path (wrong port, stranger peer, reverse initiation and removal of the namespace rule all
denied), and DNS containment after a real Docker container restart. The `Traceback` in
that log is the deliberate firewall-drift test. Safe to merge once marked ready for review.

## What is needed from you, in order

| Gate | Deliverable | Notes |
|---|---|---|
| G1 | Mark #329 ready for review | Owner merges after CI; do not merge yourself |
| G2 | **Destination list proposal** | Region and addresses must come from IBKR's published information plus the owner's verification. Do not derive them from DNS lookups in the namespace. Include hostnames, IPv4, ports 4000/4001 and whether 443 is needed for login, with expiry/TTL. Leave actual approval to the owner |
| G3 | **DNS decision** | Fixed mappings (`static_hosts`) vs an approved alternative. Evidence with a real gateway *start without login*: which names does the Java process resolve? Capture and report. Do not widen the policy to make a name resolve |
| G4 | **Startup ordering and persistence** | Policy installed before the vendor process on the real host; survives container restart and host reboot; failure to install means the gateway does not start. The lab covers an idle container only |
| — | Rehearsal restore | Latest dump at the current Alembic head, on Contabo, same commit and images as the cutover; row counts exact; no IBKR login |
| — | Readiness check | Per point 4 above, for the cutover's step 5 |

Please send PR numbers to the owner as each gate lands; each gets an independent review
before the Sunday 20 Dec go/no-go (or the fallback go/no-go on Wed 23 Dec).

## Constraints that still apply (verbatim intent)

Do not remove the gateway startup lock, connect to IBKR, enable execution, change DNS,
stop Hetzner or modify Hetzner production. Keep the Contabo production database empty and
trading disabled. Coordinate before changing shared resources.
