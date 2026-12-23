## Unreleased — Disabled boot-time quarantine unit

- Adds `quarantine_boot.py` and `olbos-quarantine.service`, which would load only the drop-only quarantine before Docker starts. Disabled (`BOOT_QUARANTINE_ENABLED=False`) and not installed on any host.
