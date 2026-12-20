"""OFFLINE candidate: the L2 rule set for the private backend-to-Gateway path.

Renders only. It never applies rules, starts Docker, resolves names, or
authorises anything; ``activation_authorized`` is a constant False. It replaces
the blanket-drop ``olbos_ibkr_l2`` bridge table from ``ibkr_egress`` with one
that additionally lets exactly two reviewed endpoints talk, and nothing else:

* backend -> gateway TCP 4004 (new, established); gateway -> backend replies
  from port 4004 (established only) -- the gateway can never open a connection
  to the backend, and the backend can reach no other port;
* ARP between those two endpoints only, with sender/target IP and MAC pinned,
  so a third container cannot answer or poison either side;
* every other frame on either dedicated bridge is dropped, as before.

Identity (veth, MAC, IPv4, container, network and endpoint ids) comes from a
separately reviewed inventory, validated by ``ibkr_ops46_endpoint.validate``;
the backend plays that module's "diag" role. veth names change when a
container restarts, so this ruleset is only valid for the inventory it was
rendered from and must be re-rendered, re-verified and replaced atomically
after any restart -- never edited in place.

KNOWN LIMIT (see PRIVATE_PATH_DESIGN.md): an ``accept`` here ends only THIS
chain. If ``br_netfilter`` is active, bridged IPv4 also traverses the inet and
Docker (iptables/nft) forward chains, which drop it. ``render`` therefore
cannot make the path work on such a host; the host evidence must show
``bridge-nf-call-iptables`` is 0 for the dedicated bridges, or the design must
change.
"""
import re

from ibkr_egress import BRIDGES
from ibkr_ops46_endpoint import validate

TABLE = "olbos_ibkr_l2"
PORT = 4004
ACTIVATION_AUTHORIZED = False


def inventory(expected, actual):
    """Validate a backend/gateway inventory pair; returns (backend, gateway)."""
    for side in (expected, actual):
        if not isinstance(side, dict) or set(side) != {"backend", "gateway"}:
            raise ValueError("membership drift")
    validate({"diag": expected["backend"], "gateway": expected["gateway"]},
             {"diag": actual["backend"], "gateway": actual["gateway"]})
    return expected["backend"], expected["gateway"]


def _arp(src, dst, operation):
    # Requests are broadcast: only the sender (IP+MAC) and the wanted IP can be
    # matched. Replies are unicast: both ends are pinned.
    target = f'arp daddr ether {dst["mac"]} ' if operation == "reply" else ""
    daddr = f'ether daddr {dst["mac"]} ' if operation == "reply" else ""
    return (f'iifname "{src["veth"]}" oifname "{dst["veth"]}" ether type arp '
            f'ether saddr {src["mac"]} {daddr}arp operation {operation} '
            f'arp saddr ip {src["ip"]} arp saddr ether {src["mac"]} '
            f'arp daddr ip {dst["ip"]} {target}counter accept')


def _ip(src, dst, side, state):
    return (f'iifname "{src["veth"]}" oifname "{dst["veth"]}" '
            f'ether saddr {src["mac"]} ether daddr {dst["mac"]} '
            f'ip saddr {src["ip"]} ip daddr {dst["ip"]} '
            f'tcp {side} {PORT} ct state {state} counter accept')


def render(expected, actual):
    """Full atomic replacement for the dedicated bridges' L2 table."""
    backend, gateway = inventory(expected, actual)
    for item in (backend, gateway):
        if not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", item["veth"]):
            raise ValueError("invalid interface")
    bridges = ", ".join(f'"{b}"' for b in sorted(BRIDGES.values()))
    rules = [
        _arp(backend, gateway, "request"), _arp(gateway, backend, "reply"),
        _arp(gateway, backend, "request"), _arp(backend, gateway, "reply"),
        _ip(backend, gateway, "dport", "{ new, established }"),
        _ip(gateway, backend, "sport", "established"),
    ]
    body = "\n".join(f"        {r}" for r in rules)
    # Declare, delete, redefine: one nft transaction, so there is never a
    # moment with the table absent or half-installed.
    return (f"table bridge {TABLE}\n"
            f"delete table bridge {TABLE}\n"
            f"table bridge {TABLE} {{\n"
            f"    chain isolated_forward {{\n"
            f"        type filter hook forward priority -300; policy accept;\n"
            f"{body}\n"
            f"        meta ibrname {{ {bridges} }} counter drop\n"
            f"        meta obrname {{ {bridges} }} counter drop\n"
            f"    }}\n"
            f"}}\n")
