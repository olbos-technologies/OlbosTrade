## Unreleased — the private Gateway can be given a start command, off by default

- A separate Compose overlay replaces the Gateway's startup lock with the vendor entrypoint, only with `OPS4_START_UNLOCKED=yes`; the existing files stay locked and nothing uses the overlay by itself.
- The startup gate now requires the password file to be owned by the image user (1000) in a root-only directory: a root-owned file, as required before, was unreadable to the Gateway.
