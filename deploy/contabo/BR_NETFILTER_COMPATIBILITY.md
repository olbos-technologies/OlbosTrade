# OPS-4 br_netfilter compatibility candidate — offline, not executable

The owner reported both dedicated bridges created empty, ICC false, IPv6 off,
and bridge-nf-call-iptables/ip6tables/arptables=1 after creation on the shared
Contabo host (Docker 29.10.0). FORWARD is DROP, jumps to DOCKER-USER then
DOCKER-FORWARD before UFW; DOCKER-USER is empty. iptables reports nf_tables;
this is evidence consistent with the iptables compatibility backend, not
proof of native Docker nftables configuration or actual packet behavior.

The offline candidate derives:
- unchanged exact MAC/IP/veth/ARP L2 policy from ibkr_private_path;
- two same-broker-bridge IPv4 TCP 4004 directional conntrack permits ahead of
  the existing blanket broker drops in the inet guard, leaving other rules intact;
- structured rule arguments for a dedicated DOCKER-USER child chain, with exact
  physical bridge ports, source/destination /32, protocol, port, direction and
  conntrack states; final DROP, no broad host rule. The hook is same bridge only.

This is NOT an installer, plan approval, active control, or packet proof.
The user-chain acceptance can bypass subsequent UFW forward processing for
that exact flow; confirm owner firewall intent. Do not change global sysctls,
Docker daemon firewall backend, UFW, Docker-owned chains, or existing
network settings. The current firewall_apply remains unchanged and disabled.

## Required implementation and real packet proof before activation

1. Disposable Docker 29 lab with br_netfilter=1, ICC=false, internal broker
   bridge and default FORWARD DROP. Verify actual Docker iptables backend
   and rule ordering including UFW-equivalent rules; no host under production.
2. Verify actual positive TCP 4004 connection and return traffic only, denied
   reverse initiation, wrong port, third peer, spoofed IP/MAC, ARP spoof, IPv6,
   host/other bridge, direct egress and unapproved destination. Verify unrelated
   traffic unchanged. Trace physical bridge ports and nft hook ordering,
   including ARP and conntrack; a green syntax check is not packet proof.
3. Resolve backend start ordering with an inert quarantine that blocks before
   either endpoint attaches. Never waive PRIVATE_PATH_APPROVED preconditions
   or use production storage for the lab. Reconcile real endpoint identity.
4. Integrate the exact rules with existing nft transaction and namespace policy,
   with an owned child chain and single exact hook; preserve other DOCKER-USER
   entries. Validate backend, jump order, all exact rules, kernel and container
   identities before and after application, bind into approval/fingerprint,
   handle drift/restart/reboot, prevent duplicate hooks, tested rollback of only
   owned state. Install default-deny safeguards before any permit; remove permits
   before removing guards, contain on failure. No automatic startup.
5. Independent review and explicit owner approval of changes and live host actions.
   Until then keep both empty networks, Gateway lock and broker-write refusal.

Official background: https://docs.docker.com/engine/network/firewall-iptables/
and https://docs.docker.com/engine/network/firewall-nftables/.
