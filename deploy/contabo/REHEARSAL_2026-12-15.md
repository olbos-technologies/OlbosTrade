# Contabo restore rehearsal record — 2026-12-15

Evidence only. Records one offline restore rehearsal; it authorises nothing.
Hetzner remains the sole execution instance. No DNS, broker, app start or
production-volume restore took place.

## Source and archive

- Source: Hetzner `olbostrade-db`, database `olbostrade`, deployed commit `79d212a`.
- Archive restored: `/root/olbos-migration/olbostrade.dump` (custom format, taken
  2026-12-13, 65,925,114 bytes).
- SHA-256 `73fbd216e9afb6f62679aae9c91b37f4b7e0a89852aeaaaaf33feb665d10efd9`,
  identical on Hetzner and Contabo (checked 2026-12-15).
- A newer dump was also taken on Hetzner: `olbostrade-20261215T081647Z.dump`,
  64 MB, SHA-256 `f3039da9eae02c7acb70b9d4b31f7fc34a306686516d59abfa8805ad14a3b34b`,
  `pg_restore -l` readable. It has NOT been transferred or restored. Neither dump
  is the final cutover dump; the plan requires a fresh one after old writers stop.
- Source database size at 2026-12-15: 423 MB; Alembic revision 0046.

## Rehearsal (Contabo)

- Scratch container `olbos-rehearsal-202612150829`, image `postgres:16-alpine`,
  `--network none`, new volume `olbos-rehearsal-202612150829-data`, no published
  ports, temporary random password, no application attached.
- Verified empty before restore (0 user tables).
- Command: `pg_restore --exit-on-error --single-transaction --no-owner
  --no-privileges -U olbosquant -d olbostrade_staging < olbostrade.dump`
- **Restore exit code 0; stderr file 0 bytes.**
- Alembic revision `0046`; 49 tables; 0 invalid indexes.
- Exact row counts (selected): execution_events 562,124; signal_outcomes 186,607;
  options_scan_rejections 60,078; options_signal_history 10,941;
  portfolio_snapshots 6,004; daily_signal_snapshots 395; trades 158;
  user_sessions 180; journal_entries 121; guardrail_events 280;
  position_claims 11; users 3; organizations 3; broker_connections 1.
  The full 49-row listing was captured in the operator's terminal.

The scratch container and volume are preserved offline. Do not delete or reuse
them.

## Earlier attempt (not valid evidence)

`/root/olbos-migration/restore.log` on Contabo (2026-12-14) ends with
`relation "access_requests" already exists`: that restore ran into a non-empty
database. The container exit status 0 recorded for `olbos-restore-test` is the
Postgres server stopping, not a restore result.

## Production-candidate volume

`olbostrade_contabo_prod_pgdata` is attached to container
`nriucspkld07ozx9bbzqlxk6-db-1` (postgres:16-alpine, no published ports) and had
**0 user tables** on 2026-12-15. `olbostrade_contabo_prod_models` exists and is
unused. Nothing was restored into either.

## What this does not prove

- Row counts equal to the live Hetzner data. The live database changed after
  the dump; an exact comparison needs a quiesced source baseline at cutover.
- Application behaviour on restored data. The dump holds users, 180 sessions,
  one broker connection and organisations. Never start the application on it
  while Hetzner is the writer; a sanitising step is required first.
- Network isolation of the Coolify resources, resource headroom on the shared
  Contabo host, or any broker connectivity.

## Open items before any cutover

1. Off-site backup (no `BACKUP_*` key configured on Hetzner).
2. Hetzner dashboard `Stop coverage: 1 MISSING` to be resolved in the app.
3. Duplicate `AUTH_ENABLED` lines in Hetzner `backend/.env.prod` (all `true`);
   Basic Auth (`DASH_USER`/`DASH_PASS`) is not set.
4. Review Docker-published ports on the shared Contabo host from outside.
5. Fresh quiesced dump, checksum and baseline at cutover (OPS-5, separate approval).

---

# Addendum — 2026-12-16: rehearsal at revision 0049

Evidence only; authorises nothing. Hetzner remains the sole execution instance.

- Production moved to Alembic revision `0049` on 2026-12-15 (deploy of `ffec960`), so
  the 2026-12-13 dump (`0046`) no longer represents the schema.
- Fresh dump taken on Hetzner 2026-12-16 07:09:35 UTC (02:09 ET, market closed):
  `olbostrade-0049-20261216T070935Z.dump`, 67,427,117 bytes, custom format,
  `pg_restore -l` readable.
- SHA-256 `855dc8bd9e85296bbe0cbb418f1474f2f8cf77f7fadcdcc44b42260749dd3343`,
  identical on Hetzner and on Contabo after transfer.
- Exact per-table row counts were taken immediately before and after the dump and were
  identical (no writes during the dump), so the restore can be compared exactly.
- Scratch container `olbos-rehearsal-0049-202612160711`, `postgres:16-alpine`,
  `--network none`, new volume `olbos-rehearsal-0049-202612160711-data`, verified empty.
- Restore: `pg_restore --exit-on-error --single-transaction --no-owner --no-privileges`.
  **Exit code 0; stderr 0 bytes.**
- Restored database: 64 public tables, 0 invalid indexes, Alembic revision 0049.
- **Exact row counts of the restored database equal the source counts** (`diff` empty).
- Scratch container and volume preserved offline. Do not delete or reuse.

## Nightly off-site backup

The 06:10 UTC cron run of 2026-12-16 (`olbostrade-20261216-061001.sql.gz`, ~64 MB)
reached the Contabo backup folder, confirming the unattended copy path works.

## Still not proven

- Application behaviour on restored data (never start the app on it while Hetzner is the
  writer; sanitise sessions and broker credentials first).
- Anything about the IBKR gateway, network enforcement on the shared Contabo host, or
  execution on Contabo.
- A restore from a nightly `.sql.gz` (this drill used the custom-format dump).
