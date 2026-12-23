"""Read-only checks of the private path for the Gateway startup gate. Part of ``gateway_startup_gate``; no command of its own.

They add what the nft fingerprints cannot show: the owned iptables chain still matches the recorded baseline, the two dedicated
networks hold exactly the planned endpoints, those endpoints are still the processes the approved receipt recorded, and nothing
is attached while the guards do not verify. A missing record or an unreadable read is a failure, never a pass.

The quarantine is not inspected here: proving it needs the fingerprint from a scratch namespace, which the gate does not create.
When endpoints are attached and the guards do not verify, the gate refuses and says to check it with ``quarantine_apply.py status``.
"""
from __future__ import annotations

import hashlib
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

LAYOUT = "compatibility filter chain matches the recorded baseline and owned chain"
BINDING = "approved endpoint receipt names the running holder and backend processes"
MEMBERS = "dedicated networks hold exactly the planned endpoints"
PROTECTED = "no dedicated-bridge endpoint is attached without verified guards"
UNPROTECTED = ("endpoints may be UNPROTECTED: run quarantine_apply.py status and, unless it says verified_present, "
               "quarantine_apply.py install; attach and start nothing")


def read_allowed(argv, docker) -> bool:
    """The two extra read-only commands these checks need."""
    if argv == ["iptables", "-S"]:
        return True
    return argv[:-1] == docker + ["network", "inspect"] and argv[-1] in NETWORKS


def _members(read, docker):
    """{network: set of container ids}, or None when either network cannot be read."""
    out = {}
    for name in NETWORKS:
        result = read(docker + ["network", "inspect", name])
        try:
            data = json.loads(result.stdout) if result.returncode == 0 else None
            containers = data[0]["Containers"]
            if len(data) != 1 or not (containers is None or isinstance(containers, dict)):
                return None
        except (ValueError, TypeError, KeyError, IndexError):
            return None
        out[name] = set(containers or {})
    return out


def check(read, *, docker, trusted_bytes, inspect_pid, holder_id, holder_pid, guards_verified, owner_uid, lstat,
          filter_baseline=FILTER_BASELINE, filter_owned=FILTER_OWNED, endpoint_binding=ENDPOINT_BINDING):
    """([(label, ok, detail)], digest of the verified path state or None)."""
    layout_digest = None
    baseline = trusted_bytes(filter_baseline, owner_uid, lstat, private=True)
    owned = trusted_bytes(filter_owned, owner_uid, lstat, private=True)
    observed = read(["iptables", "-S"])
    if baseline is not None and owned is not None and observed.returncode == 0:
        try:
            layout_digest = layout.verify_installed(baseline.decode(), observed.stdout, owned.decode())
        except (ValueError, UnicodeDecodeError):
            layout_digest = None

    processes = None
    raw = trusted_bytes(endpoint_binding, owner_uid, lstat, private=True)
    try:
        recorded = json.loads(raw)["processes"] if raw is not None else None
        holder, backend = recorded
        ids_ok = all(_FULL.fullmatch(p["id"]) and type(p["pid"]) is int and p["pid"] > 1 for p in recorded)
        if (ids_ok and holder["id"] != backend["id"] and holder["id"] == holder_id and str(holder["pid"]) == holder_pid
                and inspect_pid(backend["id"]) == str(backend["pid"])):
            processes = [(holder["id"], holder["pid"]), (backend["id"], backend["pid"])]
    except (ValueError, TypeError, KeyError, AttributeError):
        processes = None

    members = _members(read, docker)
    planned = bool(processes and members is not None
                   and members[ibkr_egress.BROKER] == {processes[0][0], processes[1][0]}
                   and members[ibkr_egress.EGRESS] == {processes[0][0]})
    nothing_attached = members is not None and not any(members.values())
    protected = nothing_attached or bool(guards_verified and layout_digest)

    results = [(LAYOUT, layout_digest is not None, ""), (BINDING, processes is not None, ""),
               (MEMBERS, planned, ""), (PROTECTED, protected, "" if protected else UNPROTECTED)]
    digest = None
    if layout_digest and planned:
        digest = hashlib.sha256(json.dumps([layout_digest, processes], separators=(",", ":")).encode()).hexdigest()
    return results, digest
