# OPS-4.6A/B — isolated daemon and persistence experiment

Base: 6b4cb918587d825a9e30edf70c4cf1030c4160aa. Branch: codex/ops46ab-isolated-network-lab.

This is an offline candidate, not a production installer. Existing Compose,
gateway startup lock, firewall renderer, guard, scheduler and OPS-4.5 adapter
are unchanged. No credentials, vendor traffic, DNS changes or server access.

The mandatory backend CI step uses a separate network/mount namespace, private
Docker socket, data and exec roots, local scratch image and synthetic DNS sink.
It requires positive UDP/TCP embedded forwarding before a negative capture
test, and repeats after daemon restart and simulated loss of nft kernel state.
A missing positive control fails rather than silently skipping.

The lab-wide DNS policy is NOT appropriate for a shared production host.
The synthetic private endpoint TCP test from OPS-4.5 remains mandatory.
Production endpoint binding, identity drift, dedicated daemon boot service,
persistent root-owned policy, supervised guard and actual disposable VM reboot
remain outstanding. The simulated cold reload is explicitly not a real reboot.
No production startup path is changed. No gateway unlock is authorized.

Evidence: CI must be inspected at the exact head; no pass claimed before logs.

The synthetic upstream is a local outer-namespace address, so INPUT must also
be denied (not only OUTPUT and FORWARD). Test direct container DNS in addition
to embedded resolution during each protected phase.

CI at 61d22db failed on embedded UDP baseline; logs exposed shared containerd socket. Candidate now launches a private containerd and mounts namespace-local sysfs. Direct container positive controls are mandatory. The endpoint renderer validates exact immutable container/network/endpoint IDs, interface, MAC and IPv4; tests cover membership and startup prerequisite drift. It is not wired into production. Real boot-service supervision and VM reboot evidence remain outstanding.

Next iteration preserves Copilot's cgroup fix and adds a mandatory actual rendered
bridge packet experiment, MAC drift, firewall tamper and containment callback
checks. A root-owned no-follow policy snapshot is digest checked before nft
syntax check and application in the lab. The supervisor callback contract
requests containment on failure or exit; it is not yet an installed boot service,
OS-level watchdog, or proof of termination on SIGKILL. Synthetic IDs in the
packet lab are not Docker inventory evidence. Actual VM reboot remains a release
blocker. No production configuration changed.

CI at aae4c89 passed 19 unit tests, rendered packet controls and actual MAC drift rejection but failed the restored authorized TCP probe. Re-pin synthetic bridge FDB and neighbor records before recovery probe; approved policy unchanged. Added mandatory independent parent/child termination experiment and boot-order design. Real systemd integration and VM reboot remain unverified.

CI at 1d8e105 passed 19 units, rendered packet enforcement, MAC restoration,
firewall tamper callback and actual synthetic SIGTERM/SIGKILL containment.
Private dockerd/containerd booted but direct UDP baseline timed out. Move the
synthetic upstream from a routed loopback address to the explicit egress bridge
gateway, retain both direct and embedded UDP/TCP capture gates, and print routes.
The reachability diagnosis is a hypothesis until CI passes. New mandatory real
systemd transient-unit test checks failed prerequisite and guard death dependency
containment on the disposable hosted runner. It installs no persistent service
and uses synthetic processes only; actual boot/reboot and production integration
remain blocked.

Baseline 029dfaf: all three CI jobs green; backend 4716 passed, one expected failure; PostgreSQL 230 passed zero skipped; frontend 1292; E2E 592. Added read-only Docker/kernel inventory contract and mandatory discovery tests, locked systemd unit templates, and offline QEMU serial-evidence harness. Actual inventory against live disposable Docker, executable boot-service integration, independent watchdog enforcement and reviewed guest fixture/reboot evidence are still outstanding. No production startup path changed.

Baseline ef73814: all three checks passed, backend 4721 passed/1 xfailed,
PostgreSQL 230 passed/0 skipped, frontend 1292, E2E 592. New mandatory lab
collects real Docker/kernel endpoint inventory and rejects a third attached
container. Added namespace-only policy and watchdog executables and actual
policy digest/guard drift test. The persistent service templates remain locked
and are not connected to these executables; the watchdog test is not a complete
systemd integration test. Reboot evidence validator now rejects malformed UUIDs
and rechecks the copied image digest; mandatory unit tests validate evidence
shape, not a real reboot. Reviewed guest fixture remains unavailable.

CI at 3011d5b failed nft syntax validation on the lab fixture. Corrected
multiline rules, retained digest and syntax gates, and added correctly hashed
invalid-policy rejection. Persistent unit templates now reference disposable
executables and a private named namespace; mandatory hosted CI exercises the
actual template dependency graph using uniquely named runtime units and a
synthetic sleep workload. Repository workload remains /usr/bin/false. Runtime
unit is a synthetic readiness process, not Docker. Actual guest reboot remains
blocked on reviewed guest image/driver; no claim of boot persistence or production
activation. New tests require CI evidence.
