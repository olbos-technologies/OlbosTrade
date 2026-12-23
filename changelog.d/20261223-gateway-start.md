## Unreleased — the private Gateway can be started once the owner approves, and is off until then

- A separate Compose overlay replaces the Gateway's startup lock with the vendor entrypoint, only with `OPS4_START_UNLOCKED=yes`; the existing files stay locked and nothing uses the overlay by itself.
- The startup gate now requires the password file to be owned by the image user (1000) in a root-only directory: a root-owned file, as required before, was unreadable to the Gateway.
- `gateway_start.py` can draft the start approval and the activation file (`--draft-start-approval`, `--draft-activation`); no command produced either value before, so no start was possible. Only the owner installs them.
- A single generated Compose file joins the backend to the private broker network, since Coolify takes one file; a test keeps it equal to the base plus overlay.
