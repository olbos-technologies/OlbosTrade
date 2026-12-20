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

## Still not covered by this evidence

- **A real reboot** with the marker present: no reboot is performed here. It needs a separate owner approval and a disposable or planned window.
- The `gate` subcommand: it always ends REFUSED until the isolation design (Gateway sharing the holder's namespace) is wired in; it is not run for evidence yet.
- Anything about Hetzner, IBKR login, or trading.
