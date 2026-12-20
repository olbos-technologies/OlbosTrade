"""Offline private Gateway candidate: validates inventories and renders only.

Host veth/iflink provenance, namespace-mode observation, host bridge netfilter,
and exact policy install/verification are separate prerequisites. No activation.
"""
from ipaddress import IPv4Interface, IPv4Network
from ibkr_egress import BROKER, EGRESS, validate_networks
from ibkr_namespace_policy import render as namespace_rules
from ibkr_private_path import render as bridge_rules


def candidate(expected, observed, networks, *, mode, interface, writes, execution):
    if writes is not False or execution is not False:
        raise ValueError("read-only rehearsal required")
    if not isinstance(expected, dict) or set(expected) != {"backend", "holder"} or expected != observed:
        raise ValueError("endpoint inventory drift")
    try:
        holder, backend = expected["holder"], expected["backend"]
        if mode != "container:" + holder["id"]:
            raise ValueError("gateway must share the idle holder namespace")
        validate_networks(networks, holder["id"], backend_id=backend["id"])
        broker, egress = (next(n for n in networks if n["Name"] == name) for name in (BROKER, EGRESS))
        if (not broker["Id"] or not egress["Id"] or broker["Id"] == egress["Id"]
                or broker["Id"] != holder["network"] or broker["Id"] != backend["network"]):
            raise ValueError("network identity drift")
        subnet = IPv4Network(broker["IPAM"]["Config"][0]["Subnet"])
        for endpoint in (backend, holder):
            member = broker["Containers"][endpoint["id"]]
            address = IPv4Interface(member["IPv4Address"])
            if (address.network != subnet or str(address.ip) != endpoint["ip"]
                    or address.ip in (subnet.network_address, subnet.broadcast_address)
                    or subnet.prefixlen < 8 or member["MacAddress"] != endpoint["mac"]
                    or member["EndpointID"] != endpoint["endpoint"] or member.get("IPv6Address")):
                raise ValueError("unexpected private endpoint")
        remote = egress["Containers"][holder["id"]]
        remote_addr = IPv4Interface(remote["IPv4Address"])
        remote_subnet = IPv4Network(egress["IPAM"]["Config"][0]["Subnet"])
        if (remote_addr.network != remote_subnet or remote_addr.ip in (remote_subnet.network_address, remote_subnet.broadcast_address)
                or remote.get("IPv6Address") or not remote["EndpointID"] or not remote["MacAddress"]
                or remote["EndpointID"] in (backend["endpoint"], holder["endpoint"])):
            raise ValueError("unexpected egress endpoint")
        def private(items):
            return {"backend": items["backend"], "gateway": items["holder"]}
        def namespace(items):
            return {"diag": items["backend"], "gateway": items["holder"]}
        return {"bridge": bridge_rules(private(expected), private(observed)),
                "namespace": namespace_rules([], expected=namespace(expected), actual=namespace(observed), interface=interface),
                "activation": False}
    except (KeyError, TypeError, AttributeError, StopIteration) as exc:
        raise ValueError("incomplete network or endpoint inventory") from exc
