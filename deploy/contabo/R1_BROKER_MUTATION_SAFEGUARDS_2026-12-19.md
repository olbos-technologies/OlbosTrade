# R1 — zero broker writes on Contabo until activation approval (specification)

**Specification and acceptance tests for Codex's implementation. Not implemented.** Written 2026-12-19
after Codex's independent review of the cutover operator sheet. Owner direction: *no order can be placed,
cancelled or modified on Contabo before the owner's separate activation approval.*

## Hard precondition (P0)

R1 must be **implemented, tested and independently reviewed before any Contabo backend is given access to
a broker** (before the gateway is attached, before any read-only reconciliation, before DNS). It is not a
future placeholder. The operator sheet's Part C and the cutover go/no-go list it as a blocker.

## Why `EXECUTION_ENABLED=false` is not enough (facts at `main` `f65825ae`, source review only)

- `ReadOnlyBroker` blocks only `place_order` and `place_equity_order`; every other attribute, including all
  cancels, is proxied to the real broker.
- The scheduler's orphan sweep (`_sweep_orphaned_orders`, `dry_run=False`) and the reconciliation
  closed-symbol canceller cancel orders and consult neither execution mode, the kill switch, nor
  `EXECUTION_ENABLED`.
- Human-operated routes can write regardless: `approve_signal`, `approve_rotation_review`, `manual_trade`,
  the portfolio `cancel-orders` route, the position-rotation close paths, and the kill-switch routes
  (`engage_kill_switch_ui`, `trigger_kill_switch`, `set_kill_switch`), whose engage flow cancels all open
  orders and submits flattening orders.
- `execution_interlock` consults only the kill switch epoch, not the execution mode, so Manual mode does not stop
  an entry already past dispatch.
- The Gateway's `READ_ONLY_API=yes` (set in the Contabo candidate) is defence in depth. Its exact scope for
  cancellations has **not** been verified; R1 must not depend on it.

## Every raw write in the broker layer (to be re-enumerated by the implementer)

`IBKRClient` (`broker/ibkr_client.py`): `place_order` (`ib.placeOrder` ~L709), `place_equity_order`
(`ib.placeOrder` ~L1068, L1096, L1102; `ib.cancelOrder` ~L1093), `cancel_all_open_orders`
(`ib.cancelOrder` ~L818), `cancel_open_orders` (~L843), `cancel_orders_by_id` (~L878), and the helper
paths at ~L581 and ~L594. `AlpacaClient` (`broker/alpaca_client.py`): `place_order`, `place_equity_order`,
`cancel_all_open_orders`, `cancel_open_orders`. Also `broker/connection_scoped.py` (per-tenant clients) and
`broker/paper_commissioning.py`. Any other module that builds an `IB` object or an HTTP broker client is in scope.

## Required design

1. **Enforce at the lowest layer, for every caller and every path to a broker.** A single choke point that every write
   passes through, below the `ReadOnlyBroker` wrapper, so a new call site or a new client cannot bypass it. It must cover:
   the `ib_insync.IB` object (`placeOrder`, `cancelOrder`, `reqGlobalCancel`, `modifyOrder` and any equivalent) as used by
   `IBKRClient` **and by every other constructor of an `IB`** (alternate constructors, per-tenant clients in
   `broker/connection_scoped.py`, `broker/paper_commissioning.py`, test or diagnostic helpers); raw client objects reached
   through attribute access or `__getattr__` proxying; and every HTTP **transport** (Alpaca and any other broker's write
   endpoints, including a bare `requests`/`httpx` call). Wrapper-level refusal (`ReadOnlyBroker`, extended to cancel, modify,
   close and flatten) is a second layer, not the first.
2. **Fail closed, with explicit reviewed values on both hosts.** One setting (proposed `BROKER_WRITES_ENABLED`). **Missing,
   empty or malformed means off.** Consequently:
   - **Contabo** pins it off in `docker-compose.coolify.prod.yml`, asserted by the production-candidate contract test.
   - **Hetzner must carry an explicit, separately reviewed setting that preserves its current behaviour in its intended
     existing execution configuration.** Hetzner's compose files do **not** currently set the flag, so without that change
     R1's default-off would silently stop Hetzner from trading. It must be a scoped value tied to Hetzner's existing
     `EXECUTION_ENABLED` semantics (tests must cover those semantics as they are today), **not** a global unconditional
     enable. R1's PR must not be deployed to Hetzner until that setting exists in a reviewed change; **no Hetzner
     deployment is authorised by this specification.**
   - **Host-marker check.** The startup check for `/etc/olbos/gateway-manual-start` is only meaningful if the container can
     see the marker: the marker (or a read-only directory containing it) must be mounted into the container in the
     production candidate, and a test must show the check **sees it from inside the container**. Where the marker is
     required, an unreadable or missing mount is a **startup failure** (fail closed), not "marker absent". The marker never
     substitutes for a reviewed activation state: activation is the explicit setting plus the owner's approval.
3. **Typed, loud refusal.** A refused write raises `BrokerWritesDisabledError`, logs CRITICAL with the caller and
   method, and increments a counter exposed on `/health` detail. No silent no-op, no fake success.
4. **Every caller degrades safely.** Scheduler jobs that would write (orphan sweep, reconciliation canceller) are
   gated off by the same setting and log that they were skipped. Human routes return a clear 409/503 with a stable
   error code, never a partial result. The kill-switch routes must **still set the entry halt** but report
   `cancel_and_flatten_unavailable_writes_disabled` instead of attempting writes (owner to confirm this behaviour).
5. **Activation is a separate act.** Flipping the setting requires the owner's written activation approval, a config
   change, and a new reviewed PR that updates the pins and tests. R1 itself never enables writes.

## Acceptance tests (all must be in the R1 PR, run in CI, and independently reviewed)

| # | Test | Proves |
|---|---|---|
| T1 | **Recording fake `IB`** (records every method call and its arguments) injected into `IBKRClient`; each public method of `IBKRClient` and `AlpacaClient` parametrised, **plus** every alternate constructor, the per-tenant clients, and a raw client reached through attribute access or proxying; and a recording fake **HTTP transport** for every REST broker | every mutating method **and every raw path** raises `BrokerWritesDisabledError`; the fakes recorded **no** `placeOrder`, `cancelOrder`, `reqGlobalCancel`, `modify*` call and no write-verb request |
| T2 | **Completeness scan:** AST scan of `app/**` for any call to `placeOrder`, `cancelOrder`, `reqGlobalCancel`, `modifyOrder`, any construction of an `IB` or broker HTTP client, or any HTTP write verb to a broker host, outside the choke-point module | a new unguarded write site, constructor or transport fails CI |
| T3 | **Runtime regression:** start the backend with Contabo settings against a recording fake broker holding an orphaned order and a position without a stop; run the scheduler through several reconciliation ticks | **zero** broker write calls of any kind; jobs log "skipped" |
| T4 | **Every human route that can write** (`approve_signal`, `approve_rotation_review`, `manual_trade`, `cancel-orders`, rotation close paths, kill-switch routes), parametrised, with the setting off | a stable refusal, no broker call recorded, kill-switch entry halt still set |
| T5 | **Config:** off when unset, empty or garbage; startup refuses with it on and the manual-start marker present; with the marker required, an unreadable or missing mount **fails startup**; the marker is demonstrably visible from inside the container; the production candidate pins it off; **Hetzner's reviewed compose sets its explicit value** | no accidental activation, and no accidental Hetzner shutdown |
| T6 | **Setting on (test only), recording fake, under today's `EXECUTION_ENABLED` semantics (true and false):** writes pass through exactly as before | R1 does not change Hetzner's existing behaviour or the activated path |
| T7 | **Characterisation tests in `test_migration_freeze_safety.py` are replaced** by the above (they currently pin the unsafe behaviour: `dry_run=False`, the two blocked methods) | the suite stops describing the gap once it is closed |

Source-level tests (like today's) are not accepted as runtime verification for R1.

## Out of scope for R1

Enabling execution, any gateway login, or any deployment to Hetzner. R1's own PR changes Hetzner's behaviour **only** through the
explicit, reviewed Hetzner setting described above, whose value preserves today's behaviour; deploying it is a separate, owner-approved act.
