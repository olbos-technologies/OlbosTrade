## Unreleased — Enable the G4 exact-identity management exception (owner-approved)

- Sets `MANAGEMENT_EXCEPTION_ENABLED` to True on the owner's approval of 2026-12-20, so the startup audit accepts the four reviewed containers and the `staticroute` cron file only by exact identity or content from the owner's valid, unexpired `/etc/olbos/management-exception.json`; without that file the audit refuses exactly as before, and the start tool, firewall tool and cutover gate stay locked.
