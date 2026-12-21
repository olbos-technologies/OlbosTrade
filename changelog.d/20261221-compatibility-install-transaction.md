## Unreleased — Disabled compatibility installation transaction

- Adds a test-only compatibility transaction contract that verifies quarantine, independent rule-plan approval, guard fingerprints and exact incremental filter stages. Recovery only reverses exact owned state, refuses unrelated changes and retains quarantine. No live adapter, CLI, trusted receipt writer, release or activation.
