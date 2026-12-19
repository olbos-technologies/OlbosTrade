## Unreleased — cutover operator sheet, kill-switch correction and freeze-safety tests

- Add the draft cutover operator sheet (Hetzner freeze and record, final dump, transfer, restore into the empty Contabo database, rollback; Contabo gateway steps are placeholders until the reviewed designs land) and the freeze-safety verification.
- Correct the migration runbook and plan: the kill switch cancels every order including protective stops and flattens positions, so it must never be used to freeze the system. The freeze is Manual execution mode, which sends no orders. Record requirement R1: `EXECUTION_ENABLED=false` does not stop cancels, so the Contabo backend must not run order-cancelling jobs before the activation approval.
- Add regression tests pinning the above. Docs and tests only; no application code, deployment, broker, execution or DNS change.
