# OPS-4.2 — gateway egress candidate (offline only)

Do not execute on either server under this PR. Startup remains unconditionally
locked. No real credentials, login, deployment or broker traffic.

## Authority and scope

IBKR [Host and Ports](https://www.interactivebrokers.com/support/faq/content/host-ports-documentation-1179651256)
and [connectivity FAQ](https://www.interactivebrokers.com/support/faq/content/check-solve-connectivity-issues-affecting-104945705)
document remote TCP 4000 (market data), 4001 (login/order traffic), and
additional HTTPS 443 services. [Gateway proxy FAQ](https://www.interactivebrokers.com/support/faq/content/tws-ib-gateway-their-interaction-1179651677)
also describes web traffic. Local relay 4004 is NOT an internet destination.
Americas primary and backup hostnames are candidates only; confirm actual
paper-account region and exact version requirements with IBKR. HTTPS,
cloud settings, updates and other regions are intentionally denied until
reviewed. This limited allowlist is not a claim of complete connectivity.
Do not permit generic HTTPS, arbitrary DNS, or an entire provider CIDR.

Docker references:
https://docs.docker.com/engine/network/packet-filtering-firewalls/
https://docs.docker.com/engine/network/firewall-nftables/
https://docs.docker.com/engine/network/ (embedded DNS behavior).

## Design

Use two dedicated external IPv4 bridge networks with stable Linux interface
names olbosibkr0 (internal broker) and olbosibkr1 (egress). Disable IPv6
on both and in gateway namespace, drop NET_ADMIN/NET_RAW, no new privileges.
No published ports or shared Coolify bridge. Disable inter-container
communication on both during gateway-only phase; future backend connection
requires explicit narrowly scoped rules and separate review.
The offline Python renderer validates empty bridge metadata and produces
an independent nftables inet table. It has no host mutation or DNS calls.
Default destination file is an empty JSON array (no remote traffic).
Allow only explicit global IPv4 addresses for the documented Americas hosts
on TCP 4000/4001 and established replies, drop other traffic to/from both
bridges, including IPv6, and block host input/output on those interfaces.
No global chain policy changes, Docker chain edits or flushes. Accept in
this table does not override subsequent Docker or host drops.
The renderer does not prove topology completeness, address ownership, DNS
authenticity, bridge L2 isolation, absence of host-side proxies, or runtime
enforcement. DNS override 127.0.0.1 must be tested against actual Docker
embedded resolver behavior; it is NOT proof of DNS blocking. For future
activation use a verified non-forwarding resolver or reviewed static host
mappings (with TTL/rotation procedure); test arbitrary DNS including
127.0.0.11 and host-mediated resolution. No general DNS allow rule.
A dedicated bridge is not sufficient on its own. Same-bridge frames may
bypass inet hooks; enforce bridge isolation and test L2 paths. Check
IPv4/IPv6, NAT, host routes and actual network membership. Host root and
Docker administrators are trusted. No activation until independent review.

## Future installation procedure (separate authorization only)

1. On disposable Linux VM first, record Docker firewall backend, nft version,
   existing rules, interfaces/routes, network inventory, kernel bridge
   behavior and firewall manager reload semantics. On Contabo later take
   restricted backups, keep out-of-band console and a second SSH session.
   Do not change Docker daemon settings, global policies or shared networks.
2. Verify both names and bridge names unused and choose two unused IPv4
   subnets from full host inventory (no hardcoded subnet). With gateway
   stopped, create dedicated networks via docker network create --driver
   bridge --ipv6=false --internal (broker only), --subnet <reviewed subnet>,
   --opt com.docker.network.bridge.name=<fixed name>,
   --opt com.docker.network.bridge.enable_icc=false <network name>.
   Egress network omits --internal. Verify bridge devices and no other
   endpoints. Save only docker network inspect output for these two names
   in a private file; manually verify no overlapping host routes/subnets.
3. Start with empty destinations JSON. Later review each hostname and
   exact current A record independently against official documentation;
   record reviewer, date, TTL and account region outside the renderer.
   JSON records have hostname and ipv4 keys. No auto refresh or widening.
   Generate candidate locally:
   python deploy/contabo/ibkr_egress.py --networks networks.json
   --destinations destinations.json > candidate.nft
   (one shell line). Review the entire file.
4. Verify table inet olbos_ibkr_guard does NOT already exist. If it exists,
   stop and review ownership; never overwrite blindly. Check syntax with
   nft -c -f candidate.nft, then apply with nft -f candidate.nft ONLY
   after explicit approval. Inspect nft list table inet olbos_ibkr_guard.
   No flush ruleset, no changes to Docker tables. Check counters. Rules
   are scoped to the two dedicated interface names; prove unrelated apps
   and SSH unaffected. Do not rely on a successful syntax check.
5. Test with disposable network probes, no vendor startup, no credentials,
   synthetic destinations in an isolated lab. Verify denied direct IPv4,
   IPv6, DNS (UDP/TCP and embedded resolver), host services, other app
   networks, unsolicited inbound, same-bridge access and unexpected
   attachments. Verify only reviewed IP/port tuples and replies pass;
   confirm counters, no external published ports, and unaffected apps.
   On Contabo do not probe IBKR without separate approval. Document
   restart/reload persistence and revalidation; no automatic install
   service in this PR. Keep gateway locked if policy absent or uncertain.
6. Rollback only after stopping/removing disposable endpoints and verifying
   no gateway running. Delete ONLY the owned table with
   nft delete table inet olbos_ibkr_guard. Verify other firewall rules
   and services unchanged. Remove dedicated empty networks only if
   authorized; preserve database/model/gateway volumes. Never restore a
   global ruleset over concurrent Docker changes. For policy updates,
   design and review an atomic table replacement separately; do not
   remove the guard while gateway runs.

## Remaining release gates

Actual nft syntax/runtime verification, Docker DNS and bridge isolation,
membership drift and firewall reload handling, exact paper-account
destination list (including any necessary HTTPS), verified host secret
ownership, resource limits, independent security review, backend attachment
with no general internet route and application-level read-only checks.
The unconditional startup lock stays until a separate activation PR and
explicit operator approval. OPS-3 staging and production unchanged.

## OPS-4.3 audit and offline lab

The original forward allow could precede broker-interface denial; broker
isolation now takes precedence. A separate bridge-family forward table
olbos_ibkr_l2 denies same-bridge forwarding. Both tables must be installed
and inspected together; rollback deletes both owned tables only after
endpoints stop. The lab runs in a fresh outer network and mount namespace,
with no external interfaces, and uses synthetic addresses and listeners.
It tests positive controls first, then allowed tuples, forbidden ports,
same-bridge, cross-bridge, host access, unsolicited inbound, IPv6 and an
unrelated path; finally an empty allowlist. It never runs the gateway.
The required backend-tests CI job runs the offline lab and fails if tools or kernel support are missing. Required check names remain unchanged.
Run only on disposable Linux: sudo unshare --net --mount --propagation
private python3 deploy/contabo/ibkr_network_lab.py (one line).

Snapshot validate_gateway checks exact attachments, network IDs, member
identity and selected privileges. It is not a monitoring service.
Docker DNS forwarding (including UDP and embedded resolver), NAT behavior,
live membership drift and reload/reboot persistence remain unverified.
A host-level guard must detect missing/changed tables and stop the gateway
before permitting restart; do not activate until that design is implemented
and tested on the actual Engine. A namespace lab cannot prove Docker behavior.
The unconditional startup lock remains unchanged.

## OPS-4.4 runtime monitor candidate

Host-only ibkr_guard.py verifies exact container ID, network membership, restart policy, DNS setting and canonical nft JSON fingerprints for both owned tables. Counter changes do not invalidate fingerprints. Missing baseline, inspection errors or drift request SIGKILL of only the approved container ID. Never install or run on either production host under this PR. Generate baseline from independently reviewed rules in disposable infrastructure, not from arbitrary live state. Protect baseline with root ownership and mode 0600. No automatic startup or firewall installation. Polling has a race window and cannot guarantee zero packets after policy loss; daemon failure can prevent kill. A persistent independent default-deny mechanism and actual Docker DNS forwarding tests remain mandatory. Do not enable gateway startup. CI exercises monitor failure paths and the existing packet lab; real host reboot is not tested.

Docker DNS lab uses an internal disposable Docker bridge and a locally built scratch image containing busybox-static. It checks positive local-name answers and negative reserved-name answers over UDP and TCP, before and after container restart. This does not prove that the daemon never forwards queries or that the actual dual-network gateway is isolated. A controlled upstream capture test, firewall reload/reboot persistence and a separate independent fail-closed enforcement mechanism remain activation gates. No production service installation is authorized.

## OPS-4.4 additional integration checks

The existing isolated namespace lab now fingerprints real kernel rules, detects an added rule and atomically reloads both tables from saved policy. It reruns allowed IPv4, denied HTTPS and denied IPv6 controls. The disposable Docker lab verifies that a missing approved baseline requests a real kill, observes exit 137 and confirms no automatic restart. These tests do not establish persistence across host reboot, nor prove absence of host-mediated DNS forwarding. Those remain activation gates; no production service installation or broker activation is permitted.

The controlled DNS capture lab starts a synthetic UDP/TCP resolver inside the existing internal Docker network and verifies direct queries are captured. It compares an explicitly configured synthetic upstream with the localhost-DNS probe. Internal-network forwarding may be refused by Docker; observation counts are logged, not assumed. No packets observed at the synthetic sink is NOT evidence that host-mediated forwarding to other resolvers is impossible. Actual dual-network/daemon isolation and host reboot persistence remain release blockers. No production activation is authorized.

## OPS-4.7 candidate — independent gateway namespace policy

The new renderer generates a gateway-only inet policy with default-drop
input/output/forward, explicit reviewed IPv4 TCP 4000/4001 and established
replies, local loopback except the Docker embedded resolver and DNS, and
IPv6 denial. Output hook priority -150 is after conntrack and before output
DNAT, so the embedded resolver address is rejected before Docker port
redirection. No inbound API or HTTPS exception. Empty destinations deny all
remote traffic. It never applies rules.

The existing mandatory isolated packet lab now removes both host guards
and checks the namespace policy alone with synthetic positive/negative
controls, including synthetic local TCP and UDP to the resolver address, UDP port 53
and positive non-DNS loopback paths. An unrelated namespace must remain unaffected. This
is not yet actual Docker embedded UDP/TCP DNS capture or a vendor runtime
test: existing separate daemon lab remains required. No claim of production
enforcement, reboot persistence, or broker connectivity from these tests.

Before activation, a reviewed parent must hold an immutable gateway-only
namespace, install and attest this policy BEFORE any vendor process, remove
NET_ADMIN/NET_RAW and prevent namespace sharing, and bind startup/restart to
both host and namespace policy integrity. The vendor and diagnostic workload
must not rely on generic DNS; actual vendor static mapping requirements,
approved region/destinations, real Docker namespace lifecycle, packet capture,
host reload/reboot, private API attachment and reconciliation still require
reviewed evidence. Never apply the rendered policy to the shared host
namespace. Production Compose and unconditional startup lock unchanged.

## OPS-4.8 diagnostic integration candidate (offline only)

Namespace policy now permits narrowly related IPv4 ICMP destination-unreachable
(including fragmentation-needed) and time-exceeded only for conntrack's
original TCP tuple to the currently reviewed 4000/4001 destination set.
No general ICMP accept. The mandatory synthetic packet lab exercises a router
reject and inspects the actual namespace rule counter; empty allowlist remains
closed. This exercises error delivery, not all real path MTU discovery behavior.

The optional namespace diagnostic API contract uses matched exact endpoint
inventory and an explicit namespace interface. It permits only diag IP to
gateway IP TCP 4004 and established reply traffic. It defaults absent, refuses
partial/drifted input, and remains subordinate to the independent host bridge
veth/MAC/identity enforcement. The synthetic lab exercises the two rulesets
together with a separate private interface, wrong port, extra peer, reverse
initiation and removal of the namespace exception. No production bridge
replacement, real IBKR API, backend scheduler or vendor binary is invoked.

The static_hosts helper derives deterministic Compose-style hostname:IPv4
entries from the identical reviewed allowlist (`--format static-hosts` emits a
JSON list). The isolated Docker probe checks its generated synthetic mapping in
`/etc/hosts`. No DNS lookup, automatic address
approval, actual IBKR region/address selection or HTTPS permission. Operator
must independently verify account region, each address, TTL and expiry; fixed
mappings alone do not establish compatibility with the gateway or Java resolver.

**No Compose file wires these entries** (found at the 24 Dec 2026 cutover, where the first login ended in "connection error").
After the holder starts and before the Gateway is created, append the reviewed entry to the holder's Docker-managed hosts file,
which the Gateway shares: `docker inspect -f '{{.HostsPath}}' ibkr-namespace-holder`. Docker rewrites that file when the holder
restarts, so repeat it then, together with the firewall installation that a holder restart already requires.

**Restarting the Gateway after it stopped** (holder and backend unchanged): log out of IBKR everywhere, then run
`bash deploy/contabo/gateway_restart.sh <backend container>` from a terminal. It runs the reviewed tools in order, stops at the first
one that does not succeed, asks twice (`RESTART`, then `START`), and can be run again after a failure. It lists every filter rule Docker
added or removed since the firewall was installed (deploying or removing another application does that) and refuses any other change.
It is attended by design: never call it from cron, a unit or another script.

**Why it stops.** Another IBKR session on the same username (the phone app did this on 24 Dec 2026) ends the Gateway's session, because
the approved policy is `secondary`. The daily restart (`AUTO_RESTART_TIME`) and the Sunday sign-in (`TWS_COLD_RESTART`) are meant to
happen inside the running container; **neither has been observed on this server yet**.

The existing mandatory isolated daemon lab now exercises the namespace policy
inside a real restricted, dual-network Docker probe with both host DNS guards
removed. Synthetic capture requires positive controls, then direct and embedded
UDP/TCP DNS denial and no upstream packets; after idle container restart it
requires re-attestation/reinstallation before protected probes and stops the
probe on policy drift. The idle PID is intentionally not vendor code. This
checks lab restart and actual Docker resolver behavior, not a production
launcher, atomic start, host reboot, or trusted-host guarantee. A reviewed
namespace-holding design with capability restrictions and independently
authorized provider addresses, actual destination runtime evidence, real
read-only gateway/login checks and independent review remain mandatory. No
gateway startup lock removed; no production or staging Compose changed.
