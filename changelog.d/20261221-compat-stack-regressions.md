## Unreleased — Regression tests for the compatibility installation stack

- Adds tests that pin safety rules the stack's own tests left unproven (approval pinned across the transaction, guard drift stops the next filter operation, an unexpected owned stage is never reversed, journal records must be read-only and singly linked, guard table membership and fingerprints must not drift between reads); test-only, no production code changed.
