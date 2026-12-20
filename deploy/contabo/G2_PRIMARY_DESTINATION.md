# G2 — primary-only Gateway destination record (offline candidate; nothing applied)

`ibkr-destinations.primary.json` is the ONLY destination the Contabo Gateway path is designed to allow:

| Hostname | IPv4 | TCP ports |
|---|---|---|
| `cdc1.ibllc.com` | `8.17.22.31` | 4000 and 4001 |

The ports are fixed in the renderers (`ibkr_egress.render`, `ibkr_namespace_policy.render`), not in this file. Nothing else is allowed:
no `ndc1`, no heartbeat or backup host (`*-hb1`, `*-hb2`, owner decision D3), no HTTPS (443), no DNS (53), no IPv6, no other port.
Names come from the pinned DNS capture (G3); the address mapping below is a static host entry, never a lookup at runtime.

## Evidence (owner-supplied; not re-verified here)

Recorded on PR #345 as owner reviews (these are statements by the owner's account, and this repository cannot check them):

1. Review 6428707721 (Hetzner, read-only): the Java process holds three established connections to `8.17.22.31` (two to port 4000, one to
   4001); `getent ahostsv4 cdc1.ibllc.com` returns exactly `8.17.22.31`; the gateway's `Peer=cdc1.ibllc.com:4001` and `Region=usr`.
2. Review 6428711775 (owner Mac): `dig @1.1.1.1 cdc1.ibllc.com A +short` and `dig @8.8.8.8 cdc1.ibllc.com A +short` both returned exactly
   `8.17.22.31`.

Together these support the primary-only candidate. They do not establish the complete set of endpoints the Gateway needs at runtime (a
single point-in-time capture), broker session behaviour, or stop reconciliation.

## Conditions that still apply

- **Re-verify before cutover.** The address can change; repeat the checks from at least two resolvers and the Gateway's own `Peer=` /
  active connections immediately before any use, and re-review if anything differs. An address change is a new review, not an edit.
- Any change to this file is a deliberate, reviewed change: a test pins its exact content.
- The offline DNS capture (G3) has not yet produced evidence of the names the vendor asks for; it must not be used to widen this list.
- This record is data for the renderers. It applies no rule: the firewall apply tool ships disabled, and applying needs the owner's
  separate approval, the plan-digest activation, and the host `br_netfilter` evidence.
- Trading execution and broker writes stay disabled (`BROKER_WRITES_ENABLED=false`, the manual-start marker, the startup lock).
