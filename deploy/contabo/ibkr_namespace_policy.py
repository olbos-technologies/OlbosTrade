"""OFFLINE candidate for a second, gateway-namespace packet boundary.

Renders only; never applies rules, starts Docker, resolves names or authorizes login.
Gateway-only phase: no inbound API attachment, no DNS, no IPv6.
"""
import argparse
import json
from pathlib import Path

from ibkr_egress import approved_addresses

TABLE = "olbos_ibkr_namespace"


def render(records):
    if not isinstance(records, list):
        raise ValueError("destination list required")
    addresses = approved_addresses(records)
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
        counter drop
    }}
    chain input_guard {{
        type filter hook input priority 0; policy drop;
        meta nfproto ipv6 counter drop
        ip saddr 127.0.0.11 counter drop
        ct state invalid counter drop
        iifname "lo" ip saddr 127.0.0.0/8 counter accept
        ip saddr @ibkr4 tcp sport {{ 4000, 4001 }} ct state established counter accept
        counter drop
    }}
    chain forward_guard {{
        type filter hook forward priority 0; policy drop;
    }}
}}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destinations", required=True, type=Path)
    args = parser.parse_args()
    records = json.loads(args.destinations.read_text())
    print(render(records), end="")


if __name__ == "__main__":
    main()
