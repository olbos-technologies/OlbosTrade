## Unreleased — Disabled host tool for the compatibility firewall installation

- Adds `deploy/contabo/ibkr_compatibility_install.py`: a dry run prints the sealed plan digest; live apply is refused (`LIVE_APPLY_ENABLED=False`) until a separately reviewed change. Nothing is deployed or run on either server.
