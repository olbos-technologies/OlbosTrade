## Unreleased — OPS-4 br_netfilter compatibility candidate

- Derive an offline exact-flow inet and Docker user-chain compatibility candidate from reviewed endpoint identities; preserve the existing bridge policy and all activation locks. No operational integration or packet proof yet.
- CI: every hard coverage gate and the whole-app step now name `--cov-config` and `--cov-branch` explicitly, with a new regression step, because pytest-cov 5 only passes the config to child processes and enables branch measurement when told to (the firewall lab runs real child processes in other directories); no coverage threshold changed (six gates at 95, whole-app floor 65).
