## Unreleased — Gateway start checks accept our own containers

- The Contabo start checks no longer refuse because of the Gateway's own password file, the backend's read-only marker folder, or the way Docker spells dropped capabilities.
- A Gateway that starts correctly is no longer stopped by the check that runs straight after the start.
