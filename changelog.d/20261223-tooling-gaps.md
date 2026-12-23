## Unreleased — two missing operator commands for the private Gateway path

- `ibkr_endpoint_inventory.py` (read-only) writes the endpoint inventory the compatibility install takes, to a new root-only file for review.
- `quarantine_apply.py release` now prints the full verified-state digest and can write a draft release activation (`--draft-activation`, `--minutes`); only the owner installs it.
- The rehearsal uses those commands, accepts a gate refusal only as the single, final verdict, and removes containers only through a freshly verified daemon.
- Nothing is enabled and no server changes: every activation control stays off.
