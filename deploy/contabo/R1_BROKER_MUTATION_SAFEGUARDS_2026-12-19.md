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

1. **Enforce at the lowest layer, for every caller.** A single choke point that every write passes through,
   below the `ReadOnlyBroker` wrapper, so a new call site or a new client cannot bypass it. For IBKR that is the
   `ib_insync.IB` object (`placeOrder`, `cancelOrder`, `reqGlobalCancel`, `modifyOrder` and any equivalent) as
   used by `IBKRClient` and by every other constructor of an `IB`; for Alpaca the HTTP write methods. The wrapper
   level (`ReadOnlyBroker`) is extended to refuse cancels and any modify/close/flatten method as well, as a second layer.
2. **Fail closed by configuration.** One explicit setting, default **off** (proposed `BROKER_WRITES_ENABLED`,
   unset or unparsable means off), pinned off in `docker-compose.coolify.prod.yml`. The backend refuses to start with it
   on while `/etc/olbos/gateway-manual-start` exists, and the production candidate's contract test asserts the pin.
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
| T1 | **Recording fake `IB`** (records every method call and its arguments) injected into `IBKRClient`; each public method of `IBKRClient` and `AlpacaClient` parametrised | every mutating method raises `BrokerWritesDisabledError`; the fake recorded **no** `placeOrder`, `cancelOrder`, `reqGlobalCancel`, `modify*` call |
| T2 | **Completeness scan:** AST scan of `app/broker/**` and `app/**` for any call to `placeOrder`, `cancelOrder`, `reqGlobalCancel`, `modifyOrder` or an HTTP write outside the choke-point module | a new unguarded write site fails CI |
| T3 | **Runtime regression:** start the backend with Contabo settings against a recording fake broker holding an orphaned order and a position without a stop; run the scheduler through several reconciliation ticks | **zero** broker write calls of any kind; jobs log "skipped" |
| T4 | **Every human route that can write** (`approve_signal`, `approve_rotation_review`, `manual_trade`, `cancel-orders`, rotation close paths, kill-switch routes), parametrised, with the setting off | a stable refusal, no broker call recorded, kill-switch entry halt still set |
| T5 | **Config:** default off when unset or garbage; startup refuses with it on and the manual-start marker present; the production candidate pins it off | no accidental activation |
| T6 | **Setting on (test only), recording fake:** writes pass through unchanged | R1 does not break the activated path |
| T7 | **Characterisation tests in `test_migration_freeze_safety.py` are replaced** by the above (they currently pin the unsafe behaviour: `dry_run=False`, the two blocked methods) | the suite stops describing the gap once it is closed |

Source-level tests (like today's) are not accepted as runtime verification for R1.

## Out of scope for R1

Enabling execution, any gateway login, or any change on Hetzner (its behaviour must be unchanged: the setting is
on there, enforced by test T6 and by the Hetzner compose files not setting it off).
