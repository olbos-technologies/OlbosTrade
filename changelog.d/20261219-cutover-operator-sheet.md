## Unreleased — cutover operator sheet and kill-switch correction

- Add the draft cutover operator sheet (Hetzner freeze and record, final dump, transfer, restore into the empty Contabo database, rollback; Contabo gateway steps left as placeholders until the reviewed designs land).
- Correct the migration runbook and plan: the kill switch cancels every order including protective stops and flattens positions, so it must never be used to freeze the system. The freeze is Manual execution mode. Docs only; no code, deployment, broker, execution or DNS change.
