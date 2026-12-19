## Unreleased — OPS-4 item 2 offline DNS observation harness

- Prepare a manually dispatched, bounded vendor DNS observation in a disposable hosted runner with dummy credentials, a loopback-only namespace and no external route. Positive TCP/UDP controls must pass before the vendor command is invoked. No observation is treated as inconclusive.
- No production startup lock, network, database, broker connection or execution setting changes. The capture is not a destination approval or proof of successful login.
