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
not judge that the peers are trustworthy and enables nothing.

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
enabled in code since 2026-12-20 on the owner's approval; it changes nothing until the owner installs a valid, unexpired approval file.

## Drafting the approval file (owner-run; the owner approved these exact items on 2026-12-20)

The owner approved four containers by exact identity (`coolify-proxy`, `coolify`, `coolify-sentinel`, and `mcfinancial-app-1` as the reviewed read-only
application bind) and `/etc/cron.d/staticroute` by exact content, subject to revalidation of its SHA-256, with a seven-day expiry.
`management_approval_draft.py` turns the inventory proposal into the approval document. It never writes the approval path, never installs, and never enables anything.
The proposal's own digest only shows the file is consistent; its AUTHENTICITY is the digest you record independently, so the drafting takes two runs.

Run 1 collects a fresh inventory and writes a private proposal only, then shows its digest. Compare the live rows with the exact identities you reviewed and record the digest from the live inventory independently (for example in your private evidence log). If the identities differ, stop for a new owner review. Do not take the expected digest solely from an old proposal without an independently recorded digest.

```bash
set -euo pipefail
COMMIT="<the reviewed main commit you were given, 40 hex characters>"
WORK="$(mktemp -d /root/olbos-approval.XXXXXX)"
git clone -q https://github.com/olbos-technologies/OlbosTrade "$WORK/repo"
git -C "$WORK/repo" checkout -q --detach "$COMMIT"
test "$(git -C "$WORK/repo" rev-parse HEAD)" = "$COMMIT"
python3 "$WORK/repo/deploy/contabo/management_inventory.py" --write "$WORK/proposal.json"
python3 "$WORK/repo/deploy/contabo/management_approval_draft.py" --proposal "$WORK/proposal.json" --show
echo "WORK=$WORK"
```

Run 2 drafts the file. Read the cron file yourself and recompute its hash first; pass the proposal digest you recorded and the cron hash you accept:

```bash
set -euo pipefail
WORK="<the WORK directory printed by run 1>"
PROPOSAL_DIGEST="<the proposal digest you recorded, 64 hex characters>"
CRON_SHA="<the sha256 of /etc/cron.d/staticroute you accept, 64 hex characters>"
cat /etc/cron.d/staticroute
sha256sum /etc/cron.d/staticroute
install -d -m 0700 -o root -g root /root/olbos-review
python3 "$WORK/repo/deploy/contabo/management_approval_draft.py" --proposal "$WORK/proposal.json" \
  --expect-proposal-digest "$PROPOSAL_DIGEST" --expect-cron-sha256 "$CRON_SHA" --days 7 --out "/root/olbos-review/management-exception.$(date -u +%Y%m%dT%H%M%SZ).draft.json"
```

If any listed container was redeployed since the proposal was written, the helper cannot detect it (it reads the file, not Docker); run `management_inventory.py --write <new path>` again
first, because a changed container has a new identity and the audit would refuse the old file. The helper refuses a proposal that is not recent (72 hours by default), whose
peers are not exactly the four names, with malformed rows or repeated keys, a digest that is not the one you recorded, a cron hash that is not the one you reported, a file
that mentions the gateway or ibkr, and an expiry outside 1 to 14 days; it re-loads the written draft through the audit's own loader and requires every field of every row and the
cron path and hash to be identical. Read the draft, then install it without ever overwriting an existing approval:

```bash
set -euo pipefail
DRAFT="<the draft path printed above>"
DEST=/etc/olbos/management-exception.json
test -f "$DRAFT"
test ! -L "$DRAFT"
if [ -e "$DEST" ] || [ -L "$DEST" ]; then echo "refused: $DEST already exists; remove or replace it by an explicit decision, never here" >&2; exit 1; fi
test "$(id -u)" = 0
PARENT=/etc/olbos
for DIR in /etc "$PARENT"; do
  test -d "$DIR"
  test ! -L "$DIR"
  test "$(stat -c '%u' "$DIR")" = 0
  MODE="$(stat -c '%a' "$DIR")"
  test "$((8#$MODE & 022))" = 0
done
TEMP="$(mktemp "$PARENT/.management-exception.XXXXXX")"
trap 'rm -f -- "$TEMP"' EXIT
install -o root -g root -m 0400 -- "$DRAFT" "$TEMP"
ln -T -- "$TEMP" "$DEST"
ls -l "$DEST"
```

The temporary file is created in the trusted destination directory, and the hard link publishes it atomically without replacing any existing file, directory or symlink, including one created after the initial check. The trap removes only the unique temporary path. If publication fails, stop; do not retry by overwriting.

The exception is enabled in code; the audit accepts only the exact rows in a valid, unexpired file. Nothing here starts a container or approves a start.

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
