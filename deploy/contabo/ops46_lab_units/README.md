# Non-operational persistent service candidate

These templates are intentionally NOT installed, enabled or invoked by any
Compose file. They are acceptance fixtures for a reviewed disposable guest.
The policy and guard executables must be provisioned and independently audited
before use; missing executables cause systemd startup failure. No vendor
gateway command exists. Do not copy to either migration server.

The unit graph is policy -> daemon -> guard -> locked workload. The guard
uses Type=notify and systemd watchdog notifications; the workload binds to
all three dependencies and cannot restart. The workload executable is false,
so even if all prerequisites succeed it cannot activate a broker.

The QEMU harness accepts a reviewed raw guest image and SHA-256 only, copies
the image, boots with no NIC or host filesystem sharing, and requires serial
evidence from three distinct boots (valid, rebooted valid, invalid policy).
The guest image and its boot-phase driver are not provisioned in this PR:
serial evidence is guest-reported, not independent packet capture. No reboot
pass is claimed; a reviewed guest fixture and external test observation are
still required.
