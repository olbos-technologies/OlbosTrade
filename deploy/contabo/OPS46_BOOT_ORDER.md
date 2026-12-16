# Boot ordering candidate — design-only, not installable

Do not enable units on either migration server. No gateway start command is
provided. The production unconditional startup lock remains unchanged.

A dedicated future daemon requires a root-owned approved policy manifest and
an independent parent supervisor. The dependency graph is:

    approved policy verification + atomic install
      -> isolated daemon (no automatic workload restart)
      -> independent guard readiness
      -> manually authorized diagnostic workload

The daemon must depend on and be ordered after policy installation; the
workload must bind its lifetime to the guard and daemon. Guard exit, failure
or timeout must stop the workload, not restart it. A supervisor must verify
actual stopped state and alarm on containment failure. Never trust a
self-reported readiness file alone. A systemd unit implementation needs
separate review of service cgroups, restart semantics, persistent manifest
ownership and failure ordering; no unit is installed or enabled here.

Mandatory hosted CI exercises an actual synthetic child process termination
on guard SIGTERM and SIGKILL. This proves only parent-driven containment of
the child in the test, not systemd supervision or production atomicity.

Real VM reboot acceptance: isolated guest with no external NIC, approved
policy on persistent guest storage, distinct boot IDs, actual packet positive
and negative controls before and after reboot, and evidence that a missing or
altered policy prevents workload launch. Do not reboot the CI runner or any
existing server. A nested guest runner and reviewed guest image are not
currently provisioned; this gate remains outstanding.
