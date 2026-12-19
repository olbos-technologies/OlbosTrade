## Unreleased — OPS-4 item 2 offline DNS observation harness

- Prepare a manually dispatched, bounded vendor DNS observation in a disposable hosted runner with dummy credentials, a loopback-only namespace and no external route. Positive TCP/UDP controls must pass before the vendor command is invoked. No observation is treated as inconclusive.
- No production startup lock, network, database, broker connection or execution setting changes. The capture is not a destination approval or proof of successful login.

- Repeatable controls-only mode never invokes the vendor entrypoint. Before the single vendor dispatch, the owner must configure required-reviewer protection on the `ops4-offline-capture` environment and approve that run after controls pass; remove/disable the workflow after the authorized run. A typed value or environment label alone does not enforce once-only use. No automatic reruns.
- The DNS sink drops root privileges and capabilities; malformed packets are retained as hex without discarding valid names. The dummy-credential NXDOMAIN capture can show pre-authentication names only, including optional requests. It cannot discover post-authentication destinations, approve an allowlist, or complete G3. Every proposed hostname requires independent owner verification; a later separately approved real capture under fail-closed policy is still required.
