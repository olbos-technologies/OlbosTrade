# Final cutover readiness gate (offline; reports readiness, never authorises)

`cutover_gate.py --evidence evidence.json` judges ONE assembled evidence file and prints fixed labels, `PASS`/`FAIL` per condition, the
`evidence_digest`, and `cutover_authorized=false`. It reads one JSON file. It runs no command, contacts no broker, host or container, writes
nothing, and starts nothing. A pass means "every technical condition is shown together, on consistent, fresh evidence"; the cutover, the
Gateway start and the activation of trading remain the owner's separate approvals. **Refusal means stop: nothing here authorises
cancelling, modifying or creating an order to make the gate pass, and protective stops are never touched.**

## Evidence sections (each is the verbatim output of a reviewed tool)

| Section | Source | Required |
|---|---|---|
| `hetzner` | `POST /api/risk/reconciliation/authoritative` verdict on the Hetzner session, with `read_at` | authoritative, expected account, no under-covered position, no orphan order, under 6 h old and before both Contabo reads |
| `contabo` | two later verdicts from the Contabo Gateway session, `session: "contabo_gateway"` | same, ordered in time, **one fingerprint with Hetzner** |
| `order_screen` | the order-layout screen's result (PR #356; it must carry the snapshot `fingerprint`) | passed, same fingerprint, same position count, no authority claimed |
| `attestation` | `protection` block from the same route, with the operator's fresh attestation | `attested_protected` on that fingerprint, or `no_positions` for a flat account |
| `startup_gate` | the gate's failed checks (excluding its own unconditional last check) and the accepted-management digest | no problem; management `none` or a digest |
| `firewall`, `approved_policy` | the firewall apply tool's result and the owner-recorded approved fingerprints | `applied_verified` (or, on a `br_netfilter` host, the compatibility install's `verified_quarantined`), host and namespace equal the approved ones; on that second path also `release`: the JSON on the `release evidence:` line `quarantine_apply.py release` prints, with the same fingerprints, under 4 h old and before the first Contabo read |
| `write_guard` | the backend's write-guard status | writes **off**, manual-start marker **present** |
| `rehearsal` | the final rehearsal record | recent (24 h); restore, rollback, backup verified; Hetzner unchanged |
| `g2` | the destination record's SHA-256, re-verification time and addresses | the reviewed file's hash, re-verified within 24 h, `["8.17.22.31"]` only |

A reconciliation fingerprint covers every position and every resting order including permanent ids. One fingerprint across the Hetzner
read and both Contabo-session reads is therefore the evidence of cross-session order visibility and perm-id continuity, not a claim.
`captured_at` and each Contabo `read_at` must be within 15 minutes of judgement. The Hetzner `read_at` may be up to 6 hours old
(owner decision, 2026-12-23): Hetzner is stopped long before the gate runs. It must precede both Contabo reads, and all three must
still share one fingerprint.

## Owner approval

`evidence_digest` is what the owner's separate approval must bind. `approval_bound` checks a short-lived, root-owned (0400/0600, no symlink)
file `/etc/olbos/cutover-approval` with `approved=<sha256("cutover-approved|<digest>|<expires>")>` and `expires=<epoch>` (at most one hour
ahead). It only reports whether such a file matches; it never changes the gate's `cutover_authorized=false`.

## What it does not do

It does not collect evidence, prove the evidence honest, authenticate the operator, hold through a restart or market closure, handle OCA
partial fills, or run the final rehearsal. It does not replace the startup gate, the start tool or the owner's approvals.
