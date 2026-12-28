## Unreleased — Contabo keeps the broker client id that owns the existing stops

- The production setup on Contabo connects to IBKR as client 2 again, as it did before the move. IBKR lets a client cancel only its own orders; under the default id 1 the backend could not cancel the stops and take-profits placed earlier, so closing one of those positions could have left its orders behind. No migration.
