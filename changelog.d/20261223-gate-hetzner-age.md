## Unreleased — the cutover gate can accept the Hetzner read it will actually have

- The gate required the Hetzner read to be under 15 minutes old, but Hetzner is stopped hours before the gate runs, so it could never pass. It now accepts up to 6 hours, only when taken before both Contabo reads and with the same fingerprint. The Contabo limit is unchanged.
