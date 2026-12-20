"""Offline evidence cross-check only; never reads or changes a host."""
import ipaddress
import re

from ibkr_ops46_endpoint import validate
from ibkr_egress import BROKER, BRIDGES

ACTIVATION_AUTHORIZED = False
ROLES = ("backend", "gateway")


def _require(condition):
    if not condition:
        raise ValueError("unverified endpoint evidence")


def _index(rows):
    result = {}
    for row in rows:
        idx = row["ifindex"]
        _require(type(idx) is int and idx > 0 and idx not in result)
        _require(bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", row["name"])))
        _require(all(r["name"] != row["name"] for r in result.values()))
        result[idx] = row
    return result


def _derive(snapshot):
    """Correlate independently captured Docker and kernel evidence.

    Inputs are normalized read-only observations, not an authorization or
    proof of their collection provenance. See DEDICATED_HOST_ACCEPTANCE.md.
    """
    network = snapshot["network"]
    bridge = network["bridge"]
    _require(network["name"] == BROKER and bridge == BRIDGES[BROKER])
    _require(network["scope"] == "local" and network["icc"] is False)
    _require(network["driver"] == "bridge" and network["internal"] is True)
    _require(network["ipv6"] is False)
    roles = snapshot["roles"]
    _require(set(roles) == set(ROLES))
    _require(set(network["members"]) == {roles[r]["id"] for r in ROLES})
    _require(len(network["members"]) == 2)
    links = _index(snapshot["host_links"])
    bridges = [row for row in links.values() if row["name"] == bridge]
    _require(len(bridges) == 1 and bridges[0]["kind"] == "bridge")
    host_namespace = snapshot["host_netns"]
    _require(bool(re.fullmatch(r"net:\[\d+\]", host_namespace)))
    inventory, bindings = {}, {}
    for role in ROLES:
        item = roles[role]
        _require(item["running"] is True and type(item["pid"]) is int and item["pid"] > 1)
        _require(bool(re.fullmatch(r"net:\[\d+\]", item["netns"])))
        _require(item["netns"] != host_namespace)
        attachment = item["attachment"]
        member = network["members"][item["id"]]
        _require(attachment == member and attachment["network"] == network["id"])
        ip = str(ipaddress.IPv4Address(attachment["ip"]))
        prefix = attachment["prefix"]
        _require(type(prefix) is int and 1 <= prefix <= 32)
        peers = _index(item["links"])
        matches = [row for row in peers.values()
                   if (ip, prefix) in [tuple(a) for a in row["ipv4"]]]
        _require(len(matches) == 1)
        peer = matches[0]
        _require(peer["kind"] == "veth" and peer["mac"] == attachment["mac"])
        _require(peer["ipv4"] == [[ip, prefix]] and peer["ipv6"] == [])
        _require(type(peer["iflink"]) is int and peer["iflink"] > 0)
        host = links[peer["iflink"]]
        _require(host["kind"] == "veth" and host["master"] == bridge)
        _require(type(host["iflink"]) is int and host["iflink"] == peer["ifindex"])
        inventory[role] = {k: attachment[k] for k in ("network", "endpoint", "mac", "ip")}
        inventory[role].update(id=item["id"], veth=host["name"])
        bindings[role] = {
            "pid": item["pid"], "netns": item["netns"],
            "host_index": host["ifindex"], "peer_index": peer["ifindex"],
            "peer_name": peer["name"], "prefix": prefix,
        }
    _require(bindings["backend"]["netns"] != bindings["gateway"]["netns"])
    _require(bindings["backend"]["pid"] != bindings["gateway"]["pid"])
    _require({row["ifindex"] for row in links.values() if row["master"] == bridge}
             == {b["host_index"] for b in bindings.values()})
    mapped = {"diag": inventory["backend"], "gateway": inventory["gateway"]}
    validate(mapped, mapped)
    return {"inventory": inventory, "bindings": bindings,
            "host_netns": host_namespace, "bridge": bridge,
            "bridge_index": bridges[0]["ifindex"]}


def reconcile(before, after):
    """Reject drift across two captures; result is never activation authority."""
    try:
        first, second = _derive(before), _derive(after)
        _require(first == second)
    except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError):
        raise ValueError("unverified endpoint evidence") from None
    return {**first, "activation_authorized": ACTIVATION_AUTHORIZED}
