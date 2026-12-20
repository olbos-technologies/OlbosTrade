"""Item 4 B1/B2. Offline only, no Docker access or changes to production Compose.

Inputs are reviewed and separately observed endpoint inventories. Gateway is
the idle holder's private endpoint. No grant to start, attach, or trade.
"""
from ipaddress import IPv4Interface
from ibkr_egress import BROKER, BRIDGES
from ibkr_namespace_policy import render as namespace_rules
from ibkr_ops46_endpoint import render as bridge_rules


def candidate(expected, observed, network, *, mode, interface, writes, execution):
    if writes is not False or execution is not False:
        raise ValueError("read-only rehearsal required")
    if not isinstance(expected, dict) or set(expected) != {"backend", "holder"} or expected != observed:
        raise ValueError("endpoint inventory drift")
    holder, backend = expected["holder"], expected["backend"]
    if mode != "container:" + holder["id"]:
        raise ValueError("gateway must share the idle holder namespace")
    opts = network["Options"]
    if (network["Name"] != BROKER or network["Id"] != holder["network"]
            or network["Driver"] != "bridge" or network["Scope"] != "local"
            or network["Internal"] is not True or network["EnableIPv6"] is not False
            or opts["com.docker.network.bridge.name"] != BRIDGES[BROKER]
            or opts["com.docker.network.bridge.enable_icc"] != "false"):
        raise ValueError("unexpected bridge configuration")
    members = network["Containers"]
    if set(members) != {backend["id"], holder["id"]}:
        raise ValueError("unexpected bridge members")
    subnets = set()
    for endpoint in (backend, holder):
        member = members[endpoint["id"]]
        address = IPv4Interface(member["IPv4Address"])
        subnets.add(address.network)
        if (str(address.ip) != endpoint["ip"] or address.ip in (address.network.network_address, address.network.broadcast_address)
                or address.network.prefixlen < 8 or member["MacAddress"] != endpoint["mac"]
                or member["EndpointID"] != endpoint["endpoint"] or member.get("IPv6Address")):
            raise ValueError("unexpected private endpoint")
    if len(subnets) != 1:
        raise ValueError("subnet drift")
    def roles(inventory):
        return {"diag": inventory["backend"], "gateway": inventory["holder"]}
    plan, seen = roles(expected), roles(observed)
    # Existing endpoint validator checks immutable identities, IPs, MACs and veths.
    # Empty external destinations deliberately leave all vendor egress blocked.
    return {"bridge": bridge_rules(plan, seen, BRIDGES[BROKER]),
            "namespace": namespace_rules([], expected=plan, actual=seen, interface=interface),
            "activation": False}
