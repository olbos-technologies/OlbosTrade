# G4 real-host evidence (Contabo) — read-only collection

Purpose: replace "the repository says so" with what the Contabo host actually reports, for G4 (manual-start protection) and for the private backend-to-Gateway path. **Both tools are read-only and start/change nothing**; neither authorises a Gateway start, a login, execution, DNS changes or a cutover. Do not run them on Hetzner.

Run as root on Contabo from a throwaway checkout of `main` (do not touch the Coolify-managed app, and do not click Redeploy):

```
git clone --depth 1 https://github.com/olbos-technologies/OlbosTrade /root/olbos-g4-evidence && cd /root/olbos-g4-evidence
git rev-parse HEAD
python3 deploy/contabo/gateway_startup_gate.py audit
python3 deploy/contabo/g4_host_netfacts.py
```

Review `deploy/contabo/g4_host_netfacts.py` (about 150 lines, three fixed commands) and the `audit` section of `gateway_startup_gate.py` first if you want to confirm they only read. Paste the printed output, the commit hash, and the exit codes. The output contains fixed labels and booleans only (no ids, addresses, environment values or secrets).

## How the output is read

| Tool | Result | Meaning |
|---|---|---|
| `audit` | `AUTOMATED CHECKS PASSED` | No restart policy, Coolify ownership, unit, timer, cron/at, rc/init, lingering user, Docker context, risky peer container or exposed Docker API was found *by the tool's keyword searches*. **Not an all-clear**: the `[MANUAL]` lines still need a person. |
| `audit` | any `[FAIL]` | A startup bypass or unreadable check. Fix on the host (owner action), then re-run. |
| `g4_host_netfacts` | `BLOCKED` | `br_netfilter` is applying forward rules to bridged traffic, so the private path's L2 accept rules alone cannot open it. Needs a design decision (not a host-wide sysctl change on this Coolify host). |
| `g4_host_netfacts` | `UNKNOWN` | A fact could not be read; the path is not shown to work. |
| `g4_host_netfacts` | `NOT_SHOWN_TO_BLOCK` | One fact only. Docker's own forward rules, a later module load and a reboot are not covered. |

It also reports whether the two dedicated networks exist with the expected driver, internal flag, IPv6 off, bridge names, `enable_icc=false` and member counts, and whether the two `olbos_ibkr_*` nft tables are installed. Absent networks/tables are expected until the owner creates them; they are reported as such, not treated as errors.

## Management-peer inventory (read-only; evidence for the owner's review)

On the shared Contabo VPS the audit refuses Coolify's management containers (a Docker-socket mount, system paths, privilege). The owner has
accepted that plane as trusted infrastructure, but only by exact identity. To see exactly what would be accepted, as root on the **Contabo**
host (never on Hetzner), from a clone of `main`:

```bash
python3 deploy/contabo/management_inventory.py
```

It runs only the gate's read-only `docker ps` / `docker inspect` commands under the gate's lock, reads twice and refuses if the host changed
between the reads, and prints each peer's name, 12-character id, risk labels and a configuration digest prefix. `REVIEW` rows are what the
exception could represent; `REFUSED` rows (the gateway or a look-alike, a peer with no risk label, an unrepresentable identity) can never be
accepted as management; unreadable peers keep the audit refusing. Exit 0 means every peer that reaches the host can be reviewed.

`--write /root/olbos-review/management-proposal.json` saves a **proposal** (`proposal_only: true`, no decision sentence, no expiry, no role),
created exclusively with mode 0600 in a root-owned directory closed to others. It refuses to write the approval file, to overwrite, to follow
a link, or to write at all while anything is refused or unreadable. `management_exception.load` can never read a proposal as an approval:
turning reviewed rows into `/etc/olbos/management-exception.json` (decision sentence, expiry within 14 days, `role`) is the owner's own act.
A redeploy or image update of any reviewed peer changes its identity, so the inventory is re-run and the approval re-reviewed. The tool does
not judge that the peers are trustworthy and enables nothing; `MANAGEMENT_EXCEPTION_ENABLED` stays False.

## Reviewed cron files (an `@reboot` job the owner has read)

The audit refuses any `@reboot` line, by keyword. On the existing Contabo VPS `/etc/cron.d/staticroute` is one (a network route job). The
owner reads the whole file, then lists it in the same approval file as the management peers (`/etc/olbos/management-exception.json`, root-owned,
0400/0600, expiring within 14 days) under an optional `cron_files` key:

```json
"cron_files": [{"path": "/etc/cron.d/staticroute", "sha256": "<output of: sha256sum /etc/cron.d/staticroute>"}]
```

It is accepted only while the file is a regular file (not a link), root-owned, not group/other-writable, under 64 KiB, at that exact path and
with exactly those bytes, and its live lines never mention `gateway` or `ibkr`. Any change, a missing file, or an approved row with no file
refuses again. The accepted files are part of the digest the owner's activation binds. This is part of the same exception, which ships
disabled (`MANAGEMENT_EXCEPTION_ENABLED` is False); nothing changes until a reviewed change enables it and the owner approves.

## Drafting the approval file (owner-run; the owner approved these exact items on 2026-12-20)

The owner approved four containers by exact identity (`coolify-proxy`, `coolify`, `coolify-sentinel`, and `mcfinancial-app-1` as the reviewed read-only
application bind) and `/etc/cron.d/staticroute` by exact content, subject to revalidation of its SHA-256, with a seven-day expiry. `management_approval_draft.py`
turns the inventory proposal into the approval document; it never writes the approval path, never installs, and never enables anything:

```bash
set -euo pipefail
cd /root/olbos-g4-evidence2 && git pull --ff-only -q || true
install -d -m 0700 -o root -g root /root/olbos-review
cat /etc/cron.d/staticroute
sha256sum /etc/cron.d/staticroute
python3 deploy/contabo/management_approval_draft.py --proposal /root/olbos-management-proposal-dac3616a.json \
  --expect-cron-sha256 <the hash printed above, only if you accept the file> --days 7 --out /root/olbos-review/management-exception.draft.json
cat /root/olbos-review/management-exception.draft.json
```

If the proposal is older than any redeploy of a listed container, re-run `management_inventory.py --write <new path>` first: a changed container has a new identity and the old
proposal would be refused by the audit. The helper refuses a proposal whose peers are not exactly the four names, a changed or unexpected cron hash, a file that mentions the gateway or ibkr,
and an expiry outside 1 to 14 days; it re-loads the written draft through the function the audit uses. Installing it is your own act, after reading it:
`install -o root -g root -m 0400 /root/olbos-review/management-exception.draft.json /etc/olbos/management-exception.json`. Until a separate reviewed change enables the exception in code,
the file changes nothing.

## Still not covered by this evidence

- **A real reboot** with the marker present: no reboot is performed here. It needs a separate owner approval and a disposable or planned window.
- The `gate` subcommand: it always ends REFUSED until the isolation design (Gateway sharing the holder's namespace) is wired in; it is not run for evidence yet.
- Anything about Hetzner, IBKR login, or trading.

## Recorded result on the existing Contabo VPS (owner-run, 2026-12-20, `main` at `4fe9192b`)

Owner-pasted output, not verified independently. Nothing was changed or started.

- `audit`: FAILED. Docker socket or host root (2 containers: the Coolify proxy and sentinel), a dangerous host path (1; a read-only bind under `/root` of another application), host PID (1; `coolify-sentinel`), an `@reboot` line in `/etc/cron.d/staticroute` (a network route job, not a container start, but the audit's keyword check refuses any `@reboot`), and `atq` not installed (the check treated "not installed" as failure).
- `g4_host_netfacts`: `NOT_SHOWN_TO_BLOCK` (no `br_netfilter`, no `/proc/sys/net/bridge`); the dedicated networks and both nft tables are absent, as expected. Must be re-read after the networks exist, because creating bridges can change it.
- `management_inventory`: 22 reviewable peers, 20 of them labelled only `host_system_mount` although most have no bind mount at all (the classifier read a named volume in `HostConfig.Binds` as a host path), and the Coolify main container, which holds root SSH keys under `/data/coolify/ssh`, was not listed because that path was not recognised as a key directory. Both classifier mistakes and the `atq` check are corrected in the change that adds this section; the inventory and the audit must be re-run after it merges.
- Old rehearsal containers exist on this host (`olbos_final_441fefb_*`, `olbos_rehearsal_bhrt2pnr-*`, `olbos-rehearsal-202612150827` running, `olbos-restore-test`). They are not management peers; whether they hold restored data, and removing them, is the owner's decision.
