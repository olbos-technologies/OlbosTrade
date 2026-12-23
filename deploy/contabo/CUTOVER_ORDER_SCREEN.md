# Offline cutover order-screen candidate

Scope: migration preparation only. This is not a runnable cutover gate or a
broker adapter. It does not start or stop anything, open a session, query or
change orders, print identifiers, or authorize cutover.

The protective-stop attestation PR reports a point-in-time observation; it
does not reject independent opening orders or all linked order layouts.
Before a future orchestrator considers advancing, it must also screen a
fresh whole-account read locally. This deliberately conservative candidate
reuses the existing authoritative snapshot validator and refuses:

- failed, malformed, or wrong-account observations (including duplicate permanent
  or order IDs rejected by the authoritative validator);
- resting orders without a held contract or on the opening side;
- contradictory instrument metadata for the same contract identifier;
- anything but exactly one stop per held contract, optionally with one take-profit;
- a take-profit that is not an active, unrestricted GTC limit order of the exact position
  size in the same two-member OCA group of type 3 as the stop (type 3 reduces the other
  order in proportion; type 1 may cancel the stop after a partial fill and is refused);
- any parent-linked order, or an OCA group with another member;
- any other order that is not an observed active plain stop, with exact remaining
  quantity matching the absolute held quantity, positive perm ID and GTC;
- resting stops that have partially filled (total quantity differs from remaining).

A flat account with no resting orders can pass this screen. A supported
position with a single stop can also pass, but that is a layout observation
only. A True transmitted field might be the decoder default. This screen
does not prove scheduled-window or transmission state, outside-hours
execution, stop execution price, cross-session visibility, or the absence of
changes between sequential reads. It does not itself validate capture
provenance or freshness beyond the existing snapshot schema.

`POST /api/risk/reconciliation/authoritative` returns `screen` for its own snapshot as
`order_screen`; that is the gate's evidence section.

Use `screen_pair(first, second, expected_account)` to require two separately
captured passing reads with the same authoritative fingerprint; this helper refuses
reusing the same object, but cannot prove independent capture, freshness or
continuous protection. `screen(snapshot, expected_account)` judges one read.
Use these inside a future reviewed read-only
local orchestration layer; never share raw snapshots in chat or logs.
The result contains fixed reasons, counts, the authoritative snapshot fingerprint
(if available), and `observation_passed`. The orchestrator must require equality
with the stop attestation and all required broker snapshot fingerprints, as in
`cutover_gate.py`.
 `cutover_authorized` is always false. The orchestrator must bind fresh
trusted reads and positive stable order identities across sessions, repeat
operator stop attestation, confirm the actual reviewed destination,
all startup and write barriers, backup/restore and rollback readiness, and
obtain explicit owner approval. None of that is implemented by this PR.

**Refusal means stop.** No order cancellation, modification, creation or
flattening is authorized to make the screen pass. In particular, other
bracket layouts may be refused; the owner must not dismantle protective
orders to satisfy this candidate. Preserve all protective orders and do not
proceed with migration until a reviewed safe plan exists. No new broker login
or call is authorized. The existing shared Contabo and Hetzner are unchanged.
