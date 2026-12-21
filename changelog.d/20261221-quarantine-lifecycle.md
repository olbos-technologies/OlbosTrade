## Unreleased — Quarantine lifecycle tool (shipped disabled)

- Adds `deploy/contabo/quarantine_apply.py` with `status`, `install` and `release` for the two quarantine nft tables: install only adds protection (allowed with endpoints attached, never removes while one is), release revalidates guards, filter layout, members, a never-started Gateway and disabled workload before and after and re-installs the quarantine on any failure or drift; both actions stay disabled (`LIFECYCLE_ENABLED` False), with a real-nft CI lab and fake-host tests.
