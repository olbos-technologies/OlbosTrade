"""OFFLINE candidate for a second, gateway-namespace packet boundary.

Renders only; never applies rules, starts Docker, resolves names or authorizes login.
Gateway-only default: no inbound API attachment, no DNS, no IPv6.
Optional diagnostic rules require matched endpoint inventory; lab only.
"""
import argparse
import json
import re
from pathlib import Path

from ibkr_egress import approved_addresses
from ibkr_ops46_endpoint import validate

TABLE = "olbos_ibkr_namespace"


def static_hosts(records):
    """Derive explicit /etc/hosts entries from the same reviewed allowlist.

    No lookups, no implicit provider IP acceptance, no live Compose changes.
    """
    if not isinstance(records, list):
        raise ValueError("destination list required")
    approved_addresses(records)
    return sorted({f'{item["hostname"]}:{item["ipv4"]}' for item in records})


def diagnostic_rules(expected, actual, interface):
    """Require separately observed exact peer identities; do not infer trust."""
    validate(expected, actual)
    if not isinstance(interface, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", interface) or interface == "lo":
        raise ValueError("distinct namespace interface required")
    peer, gateway = expected["diag"], expected["gateway"]
    # The host bridge must independently enforce immutable endpoint/veth/MAC
    # identity. Namespace rules alone cannot prevent IP spoofing by a peer.
    incoming = (f'        iifname "{interface}" ip saddr {peer["ip"]} ip daddr {gateway["ip"]} '
                'tcp dport 4004 ct state { new, established } counter accept\n')
    outgoing = (f'        oifname "{interface}" ip saddr {gateway["ip"]} ip daddr {peer["ip"]} '
                'tcp sport 4004 ct state established counter accept\n')
    return incoming, outgoing


def render(records, *, expected=None, actual=None, interface=None):
    if not isinstance(records, list):
        raise ValueError("destination list required")
    addresses = approved_addresses(records)
    incoming = outgoing = ""
    if any(value is not None for value in (expected, actual, interface)):
        if any(value is None for value in (expected, actual, interface)):
            raise ValueError("complete diagnostic inventory required")
        incoming, outgoing = diagnostic_rules(expected, actual, interface)
    elements = " elements = { " + ", ".join(addresses) + " };" if addresses else ""
    # Conntrack runs at -200; output DNAT runs at -100. Reject Docker's
    # embedded resolver before its port redirect, including nonstandard ports.
    return f"""table inet {TABLE} {{
    set ibkr4 {{ type ipv4_addr;{elements} }}
    chain output_guard {{
        type filter hook output priority -150; policy drop;
        meta nfproto ipv6 counter drop
        ip daddr 127.0.0.11 counter drop
        tcp dport 53 counter drop
        udp dport 53 counter drop
        ct state invalid counter drop
        oifname "lo" ip daddr 127.0.0.0/8 counter accept
        ip daddr @ibkr4 tcp dport {{ 4000, 4001 }} ct state {{ new, established }} counter accept
{outgoing}        counter drop
    }}
    chain input_guard {{
        type filter hook input priority 0; policy drop;
        meta nfproto ipv6 counter drop
        ip saddr 127.0.0.11 counter drop
        ct state invalid counter drop
        iifname "lo" ip saddr 127.0.0.0/8 counter accept
        ip saddr @ibkr4 tcp sport {{ 4000, 4001 }} ct state established counter accept
        ip protocol icmp icmp type {{ destination-unreachable, time-exceeded }} ct state related ct original protocol tcp ct original ip daddr @ibkr4 ct original proto-dst {{ 4000, 4001 }} counter accept
{incoming}        counter drop
    }}
    chain forward_guard {{
        type filter hook forward priority 0; policy drop;
    }}
}}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destinations", required=True, type=Path)
    parser.add_argument("--format", choices=("nft", "static-hosts"), default="nft")
    args = parser.parse_args()
    records = json.loads(args.destinations.read_text())
    if args.format == "static-hosts":
        print(json.dumps(static_hosts(records)))
    else:
        print(render(records), end="")


if __name__ == "__main__":
    main()
