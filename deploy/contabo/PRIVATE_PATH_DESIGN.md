# Private backend → Gateway path (candidate; nothing applied, nothing activated)

Goal: the Contabo backend can reach the Gateway API (TCP 4004) over a dedicated internal broker bridge and over nothing else, with no general backend internet, no DNS dependency, no published port. Execution stays off (`BROKER_WRITES_ENABLED=false`, marker present) and the Gateway startup lock stays.

## Topology

- `olbosibkr0` (`olbostrade_contabo_broker_private`): internal, no default route, `enable_icc=false`, IPv6 off. Members: backend and the Gateway's network namespace (the holder, per the G4 isolation design).
- `olbosibkr1`: egress bridge, unchanged (G2 primary destination only).
- Backend `IBKR_HOST` is an IPv4 **literal** on `olbosibkr0` (no name resolution at all), `IBKR_PORT=4004`.

## What this change adds

`ibkr_private_path.py` renders one atomic replacement for the `olbos_ibkr_l2` bridge table: backend→gateway TCP 4004 (new, established), gateway→backend replies from 4004 (established only, so the Gateway can never open a connection to the backend), **scoped ARP** between exactly those two endpoints (sender IP+MAC pinned, replies pinned at both ends), then the existing blanket drop on both dedicated bridges. Identity comes from a reviewed inventory validated by `ibkr_ops46_endpoint.validate`; any drift refuses to render. `ibkr_private_path_lab.py` (mandatory CI step) tests it in a throwaway namespace with **real ARP**: blanket baseline blocks, replacement allows only the pair, wrong port / gateway-initiated / third-endpoint / reverse paths are denied, and a third endpoint that claims the gateway's IP cannot become the backend's neighbour.

## Findings that block activation (not solved here)

1. **`accept` does not override other tables.** It ends only its own chain. If `br_netfilter` is active (`net.bridge.bridge-nf-call-iptables=1`), bridged IPv4 also traverses the inet `olbos_ibkr_guard` forward chain (`iifname "olbosibkr0" drop`) and Docker's own forward chains (`enable_icc=false`), which drop it. The lab runs without `br_netfilter`, so it cannot catch this. The host state is **unverified**; evidence below is required before any design choice (turning the sysctl off is a host-wide change on a Coolify host and is not made here).
2. **veth names and MACs change on container restart.** The rules are valid only for the inventory they were rendered from; restart ⇒ re-inventory, re-render, atomic replace, re-verify. Wiring this into the supervised guard (and the G4 start gate) is not done.
3. **The OPS-3 backend refuses a second interface** (`test "$#" -eq 2` in `docker-compose.coolify.prod.yml`) and its `isolated` network has no broker membership. No compose change is made here: the deployed candidate is untouched and still points at `127.0.0.1:1`.
4. The existing `validate_networks` requires both bridges to be empty or to contain only the gateway; a backend member needs a reviewed validator revision.
5. Contabo's `ibkr_namespace_policy.diagnostic_rules` (inside the holder namespace) already allows the backend peer → 4004; it must be fed the same inventory.

## Read-only host evidence the owner can collect on Contabo

No state change; do not paste secrets (none are involved).

```
sysctl net.bridge.bridge-nf-call-iptables net.bridge.bridge-nf-call-ip6tables 2>&1
lsmod | grep -E '^br_netfilter|^nf_tables|^nft' 
docker version --format '{{.Server.Version}}'; docker info --format '{{.Driver}} {{.Firewall}}' 2>&1 | head -2
nft list tables
```

## Compose wiring (candidates; not deployed, not referenced by Coolify)

- `docker-compose.coolify.prod-private.yml`: overlay for the production backend. Adds exactly one interface on the broker bridge at `${PRIVATE_BACKEND_IP}` and points `IBKR_HOST` at `${PRIVATE_GATEWAY_IP}`, port 4004 (both required, no defaults, no hostnames). Its startup command equals the base command except the interface count (3) and two assertions (`BROKER_WRITES_ENABLED=false`, `PRIVATE_PATH_APPROVED=yes`); a test derives it from the base and fails on any other difference. It does not touch execution settings, volumes (the read-only marker mount) or the DB/frontend networks. With `PRIVATE_PATH_APPROVED` unset the backend refuses to start.
- `docker-compose.coolify.ibkr-isolated.yml`: the G4 isolation design the startup gate expects. An idle, unprivileged, no-capability, no-mount holder (`ibkr-namespace-holder`) owns the broker and egress attachments, the DNS override and the IPv6 sysctls; the gateway uses `network_mode: service:ibkr-namespace-holder` and has no network settings of its own. The gateway keeps the same unconditional startup lock as `docker-compose.coolify.ibkr.yml` (test-enforced identical); creating it starts no login.
- The existing deployed candidates are unchanged; tests assert they still do not reference the broker bridge.

### Open conflict: the gateway's password secret is a bind mount
The gateway's `ibkr_password` secret renders as a file **bind mount**. `gateway_startup_gate._check_mounts(strict=True)` rejects every bind for the gateway and `_isolation_problems` rejects any non-volume source under `/`, so the gate cannot pass for this compose file as written. Resolving it needs a reviewed gate change (for example allowing exactly one read-only bind, destination `/run/secrets/ibkr_password`, whose source is a root-owned, non-symlink regular file with mode 0400/0600), or another way to deliver the password. Not changed here; not hidden.

## Not claimed

Nothing here connects the real backend to the real Gateway, starts anything, or changes either server. "Works in a synthetic namespace" is not evidence about Contabo.
