"""Offline-only OPS-4.2 nftables renderer and Docker topology validator.

No subprocess, DNS, firewall changes or network access. Use reviewed inventory.
"""
import argparse
import ipaddress
import json
from pathlib import Path

BROKER = "olbostrade_contabo_broker_private"
EGRESS = "olbostrade_contabo_ibkr_egress"
BRIDGES = {BROKER: "olbosibkr0", EGRESS: "olbosibkr1"}
TABLE = "olbos_ibkr_guard"
# Candidate Americas hosts from IBKR's official host/ports FAQ.
HOSTS = frozenset(
    f"{region}{suffix}.ibllc.com"
    for region in ("ndc1", "cdc1")
    for suffix in ("", "-hb1", "-hb2")
)


def validate_networks(networks, gateway_id=None, *, backend_id=None):
    """Check selected Docker network inspect records; never inspect env."""
    if backend_id is not None and (not gateway_id or backend_id == gateway_id or not backend_id):
        raise ValueError("distinct gateway and backend required")
    validate_network_configs(networks)
    for n in networks:
        name = n["Name"]
        # Default remains empty or gateway-only. Explicit private-path review
        # permits the backend on the internal broker bridge only.
        raw_members = n.get("Containers")
        if raw_members is not None and not isinstance(raw_members, dict):
            raise ValueError("invalid member inventory")
        members = set((raw_members or {}).keys())
        wanted = {gateway_id} if gateway_id else set()
        if backend_id is not None and name == BROKER:
            wanted.add(backend_id)
        if members != wanted:
            raise ValueError("unexpected network members: " + name)


def validate_network_configs(networks):
    """The two dedicated networks' own configuration (not their members)."""
    if (not isinstance(networks, list) or len(networks) != 2 or
            any(not isinstance(n, dict) for n in networks) or {n.get("Name") for n in networks} != set(BRIDGES)):
        raise ValueError("exactly two dedicated networks required")
    for n in networks:
        name = n["Name"]
        if not isinstance(n.get("Options"), dict) or not isinstance(n.get("IPAM"), dict):
            raise ValueError("invalid network option or IPAM inventory")
        if (n.get("Driver") != "bridge" or n.get("Scope") != "local"
                or n.get("Internal") is not (name == BROKER)
                or n.get("EnableIPv6") is not False
                or n.get("Options", {}).get("com.docker.network.bridge.name") != BRIDGES[name]
                or n.get("Options", {}).get("com.docker.network.bridge.enable_icc") != "false"):
            raise ValueError("unexpected network configuration: " + name)
        configs = n["IPAM"].get("Config")
        if (not isinstance(configs, list) or len(configs) != 1 or not isinstance(configs[0], dict)
                or not isinstance(configs[0].get("Subnet"), str) or ipaddress.ip_network(configs[0]["Subnet"]).version != 4):
            raise ValueError("expected one IPv4 subnet")
    a, b = [ipaddress.ip_network(n["IPAM"]["Config"][0]["Subnet"]) for n in networks]
    if a.overlaps(b):
        raise ValueError("overlapping dedicated networks")


def approved_addresses(records):
    """Only literal, global IPv4 addresses tied to reviewed vendor hostnames.

    The caller must verify DNS answers and account region independently.
    No implicit DNS resolution, IPv6, HTTPS or broad CIDRs.
    """
    result = set()
    for record in records:
        if set(record) != {"hostname", "ipv4"} or record["hostname"] not in HOSTS:
            raise ValueError("unapproved destination hostname")
        if not isinstance(record["ipv4"], str):
            raise ValueError("IPv4 must be a literal string")
        addr = ipaddress.IPv4Address(record["ipv4"])
        if not addr.is_global or addr.is_multicast or addr.is_reserved:
            raise ValueError("destination must be a global unicast IPv4 address")
        result.add(str(addr))
    return sorted(result, key=ipaddress.IPv4Address)


def render(records):
    """Render a new dedicated nftables inet table; no global policy changes."""
    addresses = approved_addresses(records)
    elements = " elements = { " + ", ".join(addresses) + " };" if addresses else ""
    return f"""table inet {TABLE} {{
    set ibkr4 {{ type ipv4_addr;{elements} }}
    chain forward_guard {{
        type filter hook forward priority -10; policy accept;
        iifname {{ "olbosibkr0", "olbosibkr1" }} meta nfproto ipv6 counter drop
        oifname {{ "olbosibkr0", "olbosibkr1" }} meta nfproto ipv6 counter drop
        iifname "olbosibkr0" counter drop
        oifname "olbosibkr0" counter drop
        iifname "olbosibkr1" oifname "olbosibkr1" counter drop
        iifname "olbosibkr1" ct state invalid counter drop
        iifname "olbosibkr1" ip daddr @ibkr4 tcp dport {{ 4000, 4001 }} ct state {{ new, established }} counter accept
        iifname "olbosibkr1" counter drop
        oifname "olbosibkr1" ip saddr @ibkr4 tcp sport {{ 4000, 4001 }} ct state established counter accept
        oifname "olbosibkr1" counter drop
    }}
    chain host_guard {{
        type filter hook input priority -10; policy accept;
        iifname {{ "olbosibkr0", "olbosibkr1" }} counter drop
    }}
    chain host_output_guard {{
        type filter hook output priority -10; policy accept;
        oifname {{ "olbosibkr0", "olbosibkr1" }} counter drop
    }}
}}
table bridge olbos_ibkr_l2 {{
    chain isolated_forward {{
        type filter hook forward priority -300; policy accept;
        meta ibrname {{ "olbosibkr0", "olbosibkr1" }} counter drop
        meta obrname {{ "olbosibkr0", "olbosibkr1" }} counter drop
    }}
}}
"""


def validate_gateway(networks, container):
    """Offline snapshot check, not continuous enforcement."""
    cid = container["Id"]
    if not cid:
        raise ValueError("missing gateway identity")
    validate_networks(networks, cid)
    actual = container["NetworkSettings"]["Networks"]
    if set(actual) != set(BRIDGES):
        raise ValueError("unexpected gateway attachment")
    for n in networks:
        if actual[n["Name"]].get("NetworkID") != n.get("Id") or not n.get("Id"):
            raise ValueError("network identity drift")
    host = container["HostConfig"]
    if host.get("Privileged") or host.get("PortBindings") or host.get("CapAdd"):
        raise ValueError("unsafe gateway privileges or published ports")
    if not {"NET_ADMIN", "NET_RAW"}.issubset(host.get("CapDrop") or []):
        raise ValueError("missing capability restrictions")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--networks", required=True, type=Path)
    p.add_argument("--destinations", required=True, type=Path)
    args = p.parse_args()
    validate_networks(json.loads(args.networks.read_text()))
    print(render(json.loads(args.destinations.read_text())), end="")


if __name__ == "__main__":
    main()
