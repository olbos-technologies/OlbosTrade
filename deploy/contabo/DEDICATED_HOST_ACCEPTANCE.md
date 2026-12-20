# OPS-4: dedicated destination acceptance (draft, preparation only)

Owner decision: prepare a dedicated Contabo VPS for OlbosTrade only. No VPS
purchase, provisioning, deployment, production restore, broker login, firewall
installation or trading activation is authorized by this document.

The existing shared Contabo host is not the destination for this design.
Privileged management containers and external applications with Docker socket
or root access defeat the assumed isolation boundary. Leave those applications,
the reserved empty database, and Hetzner unchanged. Evidence from the old host
is historical, not transferable to the new VPS.

## Gates on the dedicated VPS

1. Provision only after separate owner approval. Use a fresh trusted OS image;
   resolve provider-side trust concerns and rotate credentials with a verified
   rollback path. Do not reuse host keys or shared-host management credentials.
2. Establish key-only SSH, limited ingress, patching, independent backups,
   restricted administrative access and a dedicated manually managed Docker
   daemon. No Coolify, remote deployment hooks, privileged peer workloads or
   unreviewed Docker socket mounts. Verify the actual host inventory rather
   than assuming a new VPS meets these requirements.
3. Re-run the host, network, kernel, restart-bypass and external-port evidence
   checks on this VPS. Confirm bridge filtering and the private and egress
   topology with packet tests; do not change global bridge sysctls to obtain
   a passing result. A dedicated VPS does not itself prove the firewall.
4. Complete G2 verified IBKR addresses, G3 offline DNS capture and review,
   G4 fail-closed manual start and restart/reboot proof, private path
   integration and R1 broker-write refusal. No vendor credentials in rehearsal.
5. Repeat exact-commit isolated restore and app rehearsal in a disposable
   volume; verify schema, row counts, authentication, WebSocket/API behavior,
   isolation and disabled execution. Keep reserved production storage empty
   until an approved cutover. Review account-wide reconciliation and protective
   stop evidence; confirm the rollback procedure.
6. Request explicit cutover approval. Do not use the kill switch or cancel
   protective orders. Only one Gateway session; separate activation approval
   after matching fresh account evidence. Retain Hetzner for rollback for at
   least seven days and the agreed stable trading observation period.

## Offline endpoint evidence candidate

`ibkr_veth_inventory.reconcile(before, after)` cross-checks two normalized
read-only observation sets, emits the existing private-path renderer inventory,
and always returns `activation_authorized: false`. It does not collect,
normalize, apply, install, authenticate or sign evidence. Matching supplied
records is **not** proof that the records came from a live trusted host.
The production collector, reviewed expected identity binding, race-free
installation and restart handling remain separate blocking work.

Normalize these observations from independent sources on the dedicated host:

- `network`: Docker network inspect name, ID, driver, scope, internal, IPv6,
  bridge name and ICC setting (boolean), with `members` keyed by complete
  container IDs. Each member has `network` (network ID), `endpoint`,
  `mac`, `ip` (IPv4 without prefix), and integer `prefix`.
- `roles`: exactly backend and gateway (the latter denotes the **namespace
  holder**, not the vendor process). Per role: container `id`, boolean
  `running`, integer `pid`, kernel `netns` identity, and `attachment`
  from independent container inspect, in the member shape above. The
  holder may be on the separate egress network; its broker attachment is
  the one represented here. Other network memberships need separate checks.
- `host_netns`: kernel network namespace link identity (net:[inode]).
- `host_links`: all host interfaces from kernel link inventory; normalize
  `ifindex`, `name`, `kind`, `master` (bridge name or null), and
  `iflink` for each relevant veth. Read the actual peer link index, not a
  guessed interface name.
- `roles[role].links`: namespace link/address inventory containing
  `ifindex`, `iflink`, `name`, `kind`, `mac`, `ipv4` (list of
  [address, prefix] pairs) and `ipv6` (list of observed addresses).
  The selected broker-facing link must have exactly its declared IPv4 and
  no IPv6. Obtain namespace identity from the inspected container PID;
  repeat both observations and refuse identity drift.

Only the two reviewed broker bridge members may appear. The reciprocal veth
indices, MAC, IPv4, bridge membership, network and endpoint IDs must agree.
An independent reviewed collector must preserve raw evidence and verify that
these normalized records are bound to the intended containers, with no PID,
namespace or link reuse race before installation. Any missing or changing
evidence refuses. No live network configuration is authorized by this candidate.
