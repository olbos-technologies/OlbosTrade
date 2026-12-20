## Unreleased — G4 classifier and audit corrections from the first Contabo host run

- A named volume listed in `HostConfig.Binds` is no longer read as a host path when a matching volume mount exists, a directory named `ssh` (Coolify's key store) is now labelled as an SSH key location, and the startup audit accepts a missing `atq` only when no `at` spool can hold a job; the evidence is recorded in `G4_HOST_EVIDENCE.md`; nothing is enabled or changed on any host.
