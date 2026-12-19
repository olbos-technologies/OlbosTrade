## Unreleased — OPS-4 item 2 offline DNS controls harness

- Prepare repeatable, manually dispatched controls in a disposable hosted runner using the immutable image, an inert shell/sleep entrypoint, dummy credentials, a loopback-only namespace and no external route. Verify TCP/UDP synthetic DNS controls, namespace identity, inert container command and cleanup. The DNS sink drops root privileges and capabilities.
- The workflow and script accept only `D1-CONTROLS-ONLY`. The Gateway launch option and executable vendor path have been removed. No production startup lock, network, database, broker connection or execution setting changes.
- Vendor DNS observation requires a separate reviewed PR, after successful hosted controls and owner configuration and verification of the required-reviewer rule on the vendor environment. No vendor code is started by this harness.
- A future dummy-credential NXDOMAIN capture can show pre-authentication names only, including optional requests. It cannot discover post-authentication destinations, approve an allowlist, or complete G3. Independently verify each proposed hostname; any later real capture requires separate approval and fail-closed policy.
