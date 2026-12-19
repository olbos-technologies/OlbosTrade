# Migration freeze — safety verification (2026-12-19)

Read-only review of the application source at `main` (merge `f65825ae`), pinned by
`backend/tests/test_migration_freeze_safety.py`. Nothing was run on either server. It
authorises nothing. Why it exists: the migration documents said "engage the kill switch"
to freeze the system, which would have cancelled every order (protective stops included)
and flattened all positions. The documents are corrected; this records what the *freeze*
actually does and does not do.

## Answers

**0. Read this first (revised after independent review).** Manual mode is a **soft freeze, not a
quiescence barrier.** The answers below are about *new automated entries at the dispatch step* and
about what the mode change itself touches. They do **not** show that no order work is happening:
`handle_signal` reads the mode once, so an entry already past that point keeps going
(`execution_interlock` checks only the kill switch epoch, never the mode); the human approval,
manual-trade and rotation routes stay callable; and the scheduler's order cancellers keep running.
The migration therefore relies on stopping the frontend and backend and on **broker-side snapshots**
(operator sheet A3b to A5), not on Manual mode alone. Source-level tests cannot show in-flight safety.

**1. Does Manual mode suppress new automated entries at the dispatch step? Yes.**
Every scan (equity, options) hands entries to `dispatch_entry`, which runs `handle_signal`.
In `MANUAL` mode `handle_signal` returns immediately: no order, not even an approval
queue. `_execute_signal` — the function that builds and submits an entry — has exactly four
callers: `handle_signal` (Autopilot only), and three routes a person calls
(`approve_signal`, `approve_rotation_review`, `manual_trade`). The scan-panel route in
Manual mode only *queues* a signal for human approval. Crypto scanning is read-only by
design. A test fails if the Manual branch does anything but return, or if a new caller
of `_execute_signal` appears.

**2. Does setting Manual mode touch the broker or the kill switch? No.**
`execution_mode.py` imports neither, and a test asserts it contains no engage, cancel,
flatten or order-placement call. The change is recorded as a `mode_change` row in
`execution_events`. Behaviour by direction (tested):
- Reducing to Manual applies **immediately** even if the database write fails; it is then
  reported as `persistence: "unconfirmed"` and retried. The operator sheet therefore requires
  `"persistence": "confirmed"` before continuing, because the restored database must carry
  a Manual row or a restart would rehydrate the older, more permissive mode.
- Raising the mode is refused if it cannot be recorded.

**3. Can the freeze cancel protective stops or flatten positions? No.**
The only code that flattens or cancels everything is `kill_switch_service.engage`, called
from exactly three human-operated routes (`engage_kill_switch_ui`, `trigger_kill_switch`,
`set_kill_switch`). Nothing in the application engages it automatically (tested).

**4. What can still modify orders while in Manual mode?**
The scheduler keeps running in Manual mode. Of its jobs:

| Job | Effect on orders | Mode-gated? | Guard |
|---|---|---|---|
| Equity / options / crypto scans | Never place orders in Manual | Yes (`handle_signal`) | — |
| `_sweep_orphaned_orders` (every 5 min) | **Can cancel** resting orders on a symbol the broker holds no position in | **No** | Never touches a held symbol or one with an open/pending Trade row; aborts on a cached book or a failed position read |
| Reconciliation closed-symbol canceller (every 5 min) | **Can cancel** the bracket of a symbol it has just booked closed at the broker | **No** | Skips symbols the broker still holds or that still have an open Trade row; unscoped read by design |
| `_backfill_equity_stops` | DB write only; submits no orders (tested) | n/a | — |
| Claim reconciliation, fills polling, position adoption | DB writes and broker reads; no orders | n/a | — |

No scheduled job *places* an order outside `_execute_signal` and the human-operated rotation
and close routes. So on **Hetzner**, between setting Manual mode and stopping the backend
(minutes), the only possible order change is the cancellation of an order that protects no
held position. A protective stop for a live position is never in that set.

**5. A finding for Contabo (not Hetzner). This is requirement R1; specification in
`R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md`.**
`ReadOnlyBroker` — what `EXECUTION_ENABLED=false` installs — blocks only `place_order` and
`place_equity_order`. **Cancels pass straight through** (tested as a pinned fact). So a
Contabo backend that is attached to a gateway with execution disabled and the scheduler
running would still run the orphan sweep and the reconciliation canceller against the real
paper account, from a restored copy of the database. Both are conservative, but "execution
disabled" does not mean "cannot modify orders". This is **requirement R1** for the Contabo
backend attachment (work-plan items 4–5):

> Until the owner's separate activation approval, no background job on Contabo may cancel,
> modify or place an order: the orphan sweep and the reconciliation canceller must be
> disabled or gated by an explicit setting that defaults to off, and the scheduler must not
> run order-affecting jobs. A test must show that a started Contabo backend issues no
> broker write of any kind against a fake broker that records every call.

## Residual risk in the Hetzner freeze (accepted by the procedure, not hidden)

- The window between setting Manual mode and stopping the backend (steps A3 → A4).
- The orphan sweep and reconciliation canceller as in the table, in that window.
- Autopilot/Copilot approvals in flight: a person approving a pending signal in the
  dashboard during the window would place an entry; the operator does not touch the
  dashboard approvals and stops the backend promptly.
- Orders already resting at IBKR (brackets, stops) are untouched by every step.

## What was not verified

Behaviour against a live broker, and in-flight entry behaviour. The tests above are **source-level
characterisation** (they read the code, because this review environment lacks the application's
dependencies) and, for the unsafe behaviours, pin what the code does *today* so a change is noticed;
they are not runtime verification and the R1 PR replaces them with behavioural no-write tests.
