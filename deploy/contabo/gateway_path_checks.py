"""Read-only checks of the private path for the Gateway startup gate. Part of ``gateway_startup_gate``; no command of its own.

They add what the nft fingerprints cannot show: the owned iptables chain still matches the recorded baseline; the complete
approved receipt still equals the live containers, interfaces, addresses, process start times, namespaces and guards (by the same
verifier quarantine release uses); the backend is read-only; and the two dedicated networks are the reviewed ones holding exactly
those endpoints. A missing record, a missing field or an unreadable read is a failure, never a pass.

The quarantine is not inspected here: proving it needs the fingerprint from a scratch namespace, which the gate does not create.
When containment cannot be established, the gate refuses and says to check it with ``quarantine_apply.py status``.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re

import ibkr_bridge_layout as layout
import ibkr_egress

# Written by the reviewed receipt publisher; ``quarantine_apply`` reads the same three paths (a test keeps them equal).
FILTER_BASELINE = "/etc/olbos/filter-baseline.iptables"
FILTER_OWNED = "/etc/olbos/filter-owned.iptables"
ENDPOINT_BINDING = "/etc/olbos/quarantine-endpoint-binding.json"
NETWORKS = (ibkr_egress.BROKER, ibkr_egress.EGRESS)
_FULL = re.compile(r"[0-9a-f]{64}")
_PID = re.compile(r"[1-9][0-9]{1,6}")

LAYOUT = "compatibility filter chain matches the recorded baseline and owned chain"
BINDING = "complete approved receipt equals the live gateway, holder, backend, interfaces and guards"
SAFE = "backend broker writes and execution are exactly false"
MEMBERS = "dedicated networks hold exactly the planned endpoints"
PROTECTED = "dedicated bridges are verifiably empty, or their endpoints are fully verified behind verified guards"
UNPROTECTED = ("containment is UNVERIFIED: run quarantine_apply.py status and, unless it says verified_present, "
               "quarantine_apply.py install; attach and start nothing")


def read_allowed(argv, docker) -> bool:
    """The exact extra read-only commands these checks (and the receipt verifier they share) need."""
    if argv in (["iptables", "-S"], ["ip", "-j", "-d", "link", "show"]):
        return True
    if argv[:1] == ["nsenter"]:
        return (len(argv) == 8 and argv[1] == "-t" and _PID.fullmatch(argv[2]) is not None
                and argv[3:] == ["-n", "ip", "-j", "addr", "show"])
    if argv[:3] != docker:
        return False
    rest = argv[3:]
    if len(rest) == 3 and rest[:2] == ["network", "inspect"]:
        return rest[2] in NETWORKS or _FULL.fullmatch(rest[2]) is not None
    return len(rest) == 4 and rest[:3] == ["inspect", "--type", "container"] and _FULL.fullmatch(rest[3]) is not None


def _one(read, argv):
    result = read(argv)
    data = json.loads(result.stdout) if result.returncode == 0 else None
    if not (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict)):
        raise ValueError("unreadable")
    return data[0]


def read_networks(read, docker):
    """Both dedicated networks, positively the reviewed ones (the shared configuration validator), else None.

    {name: {"id", "subnet", "members": {container id: (endpoint, mac, address)}}}
    """
    try:
        nets = [_one(read, docker + ["network", "inspect", name]) for name in NETWORKS]
        ibkr_egress.validate_network_configs(nets)
        out = {}
        for name, net in zip(NETWORKS, nets):
            containers = net["Containers"]                  # must be present; null is a legitimate empty membership
            if containers is None:
                containers = {}
            if net["Name"] != name or not _FULL.fullmatch(net["Id"]) or not isinstance(containers, dict):
                return None
            members = {}
            for ident, member in containers.items():
                facts = tuple(member[key] for key in ("EndpointID", "MacAddress", "IPv4Address"))
                if not _FULL.fullmatch(ident) or not all(isinstance(v, str) and v for v in facts):
                    return None
                members[ident] = facts
            out[name] = {"id": net["Id"], "subnet": net["IPAM"]["Config"][0]["Subnet"], "members": members}
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return None
    return out if len({n["id"] for n in out.values()}) == len(NETWORKS) else None


def _matches_receipt(networks, receipt) -> bool:
    """These reads, by name, show the very networks and endpoints the verified receipt records."""
    try:
        evidence, actual = receipt["network_evidence"], receipt["actual"]
        broker, egress = networks[ibkr_egress.BROKER], networks[ibkr_egress.EGRESS]
        holder, backend = receipt["processes"][0]["id"], receipt["processes"][1]["id"]
        expected_broker = {ident: (actual[role]["endpoint"], actual[role]["mac"], actual[role]["ip"])
                           for ident, role in ((holder, "gateway"), (backend, "backend"))}
        seen_broker = {ident: (ep, mac, address.split("/")[0]) for ident, (ep, mac, address) in broker["members"].items()}
        return (broker["id"] == evidence["broker_id"] and egress["id"] == evidence["egress_id"]
                and str(ipaddress.ip_network(broker["subnet"])) == evidence["broker_subnet"]
                and str(ipaddress.ip_network(egress["subnet"])) == evidence["egress_subnet"]
                and seen_broker == expected_broker
                and egress["members"] == {holder: (evidence["egress_endpoint"], evidence["egress_mac"], evidence["egress_address"])})
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False


def _backend_safe(read, docker, backend_id) -> bool:
    try:
        env = _one(read, docker + ["inspect", "--type", "container", backend_id])["Config"]["Env"]
        return isinstance(env, list) and all(
            [e for e in env if e.startswith(key + "=")] == [key + "=false"]
            for key in ("BROKER_WRITES_ENABLED", "EXECUTION_ENABLED"))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def check(read, *, docker, trusted_bytes, holder_id, gateway_id, host_fingerprint, namespace_fingerprint, guards_verified,
          owner_uid, lstat, readlink, filter_baseline=FILTER_BASELINE, filter_owned=FILTER_OWNED,
          endpoint_binding=ENDPOINT_BINDING, gateway_running=False):
    """([(label, ok, detail)], digest of the verified path state or None)."""
    import quarantine_apply as qa        # here, not at import time: it imports the gate, which imports this module

    layout_digest = None
    baseline = trusted_bytes(filter_baseline, owner_uid, lstat, private=True)
    owned = trusted_bytes(filter_owned, owner_uid, lstat, private=True)
    observed = read(["iptables", "-S"])
    if baseline is not None and owned is not None and observed.returncode == 0:
        try:
            layout_digest = layout.verify_installed(baseline.decode(), observed.stdout, owned.decode())
        except (ValueError, UnicodeDecodeError):
            layout_digest = None

    # The receipt only names which backend to look at; the shared release verifier then compares the whole receipt to live state.
    backend_id = binding_digest = None
    raw = trusted_bytes(endpoint_binding, owner_uid, lstat, private=True)
    try:
        backend_id = json.loads(raw)["processes"][1]["id"] if raw is not None else None
        if not (isinstance(backend_id, str) and _FULL.fullmatch(backend_id)):
            backend_id = None
    except (ValueError, TypeError, KeyError, IndexError):
        backend_id = None
    if backend_id and holder_id and gateway_id and layout_digest:
        binding_digest = qa.verify_endpoint_binding(
            read, {"holder_id": holder_id, "backend_id": backend_id, "gateway_id": gateway_id}, host_fingerprint,
            namespace_fingerprint, layout_digest, owner_uid=owner_uid, lstat=lstat, readlink=readlink, path=endpoint_binding,
            gateway_running=gateway_running)
    safe = bool(backend_id) and _backend_safe(read, docker, backend_id)

    networks = read_networks(read, docker)
    receipt = None
    if binding_digest:
        # Use the parsed receipt only if it is byte-for-byte (canonically) the one the verifier just accepted.
        try:
            body = json.loads(raw)
            canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
            if hashlib.sha256(("quarantine-endpoints|" + canonical).encode()).hexdigest() == binding_digest:
                receipt = body
        except (ValueError, TypeError):
            receipt = None
    planned = bool(receipt and networks is not None and _matches_receipt(networks, receipt))
    empty = networks is not None and not any(n["members"] for n in networks.values())
    protected = empty or bool(guards_verified and layout_digest and planned and safe)

    results = [(LAYOUT, layout_digest is not None, ""), (BINDING, binding_digest is not None, ""), (SAFE, safe, ""),
               (MEMBERS, planned, ""), (PROTECTED, protected, "" if protected else UNPROTECTED)]
    digest = None
    if layout_digest and planned and safe:
        digest = hashlib.sha256(json.dumps([layout_digest, binding_digest, host_fingerprint, namespace_fingerprint],
                                           separators=(",", ":")).encode()).hexdigest()
    return results, digest
