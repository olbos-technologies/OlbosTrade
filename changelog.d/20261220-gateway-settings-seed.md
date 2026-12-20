## Unreleased — Seeded Gateway settings volume tool (option A)

- Adds `deploy/contabo/gateway_settings_seed.py`, an offline, dry-run-first tool that creates a NEW Gateway settings volume holding only `Peer=cdc1.ibllc.com:4001` and `Region=usr` and reads them back, and records the two offline capture runs showing the seeded setting makes the vendor ask for `cdc1`; it never reuses a volume, starts the Gateway or widens the allowlist.
