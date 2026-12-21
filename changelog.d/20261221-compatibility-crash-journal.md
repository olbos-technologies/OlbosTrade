## Unreleased — Compatibility crash boundary evidence

- Adds a bounded immutable intent/readback journal, exact seven-stage pre/post classification and a permanent recovery-only latch, with atomic private draft records. No live integration, recovery execution, activation or production mutation. Journal hashes detect corruption, not malicious root or tail deletion.
