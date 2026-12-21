"""Compatibility adapter primitives; no production mutation runner or CLI.

The read route permits only exact inventory/filter observations. The filter
command builder returns structured commands for the transaction's owned
chain; the sole integration in this revision is the disposable CI lab.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess

import gateway_startup_gate as gate
import ibkr_br_netfilter_candidate as candidate
import ibkr_bridge_layout as layout
import ibkr_compatibility_plan as planner
import ibkr_compatibility_transaction as tx
import quarantine_apply as quarantine
from ibkr_private_candidate import validate_private_networks

LIVE_APPLY_ENABLED = False
_FULL = re.compile(r"[0-9a-f]{64}")
_PID = re.compile(r"[1-9][0-9]{1,6}")


def read_allowed(argv):
    """No mutation, file arguments, shell, Docker start, or arbitrary namespace command."""
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        return False
    if argv in (["iptables", "-S"], ["iptables", "--version"], ["ip", "-j", "-d", "link", "show"]):
        return True
    if argv[:3] == gate.DOCKER:
        rest = argv[3:]
        return ((len(rest) == 3 and rest[:2] == ["network", "inspect"] and _FULL.fullmatch(rest[2]) is not None)
                or (len(rest) == 4 and rest[:3] == ["inspect", "--type", "container"] and _FULL.fullmatch(rest[3]) is not None))
    if len(argv) == 8 and argv[:2] == ["nsenter", "-t"] and _PID.fullmatch(argv[2]):
        return int(argv[2]) > 1 and argv[3:] == ["-n", "ip", "-j", "addr", "show"]
    return False


def read_command(argv):
    if not read_allowed(argv):
        raise PermissionError("command outside read-only templates")
    return subprocess.run(argv, capture_output=True, text=True, timeout=30, env=gate.SAFE_ENV)


def _checked(read, argv):
    if not read_allowed(argv):
        raise PermissionError("command outside read-only templates")
    result = read(argv)
    if result is None or result.returncode != 0 or not isinstance(result.stdout, str):
        raise ValueError("host read failed")
    return result.stdout


def _inspect(read, args, ident):
    data = json.loads(_checked(read, gate.DOCKER + args + [ident]))
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict) or data[0].get("Id") != ident:
        raise ValueError("exact inspect identity unavailable")
    return data[0]


def observe(read, ids, *, readlink=os.readlink):
    """Read endpoint identity and the never-started Gateway contract twice.

    Reuses the endpoint-binding collector, with guard/layout fields explicitly
    omitted because this is pre-install evidence, not a release receipt.
    """
    def once():
        snap = quarantine.endpoint_snapshot(
            lambda argv: _checked_result(read, argv), ids, None, None, None, readlink=readlink)
        snap = {k: v for k, v in snap.items() if k not in ("host", "namespace", "filter_layout")}
        backend = _inspect(read, ["inspect", "--type", "container"], ids["backend_id"])
        env = backend["Config"]["Env"]
        if not isinstance(env, list) or not all(isinstance(v, str) for v in env):
            raise ValueError("backend environment unreadable")
        for key in ("BROKER_WRITES_ENABLED", "EXECUTION_ENABLED"):
            if [v for v in env if v.startswith(key + "=")] != [key + "=false"]:
                raise ValueError("backend is not explicitly read-only")
        nets = [_inspect(read, ["network", "inspect"], ident)
                for ident in (snap["network"], snap["network_evidence"]["egress_id"])]
        actual = snap["actual"]
        if validate_private_networks(actual["backend"], actual["gateway"], nets) != snap["network_evidence"]:
            raise ValueError("network evidence changed")
        return snap, nets
    a, _ = once()
    b, nets = once()
    if a != b:
        raise ValueError("endpoint identity changed during read")
    return b, nets


def _checked_result(read, argv):
    # The reused collector expects a CompletedProcess-shaped object.
    if not read_allowed(argv):
        raise PermissionError("command outside read-only templates")
    return read(argv)


def initial_plan(read, *, records, expected, ids, quarantine_verified,
                 marker_verified, readlink=os.readlink):
    """Construct a read-only initial plan; never writes approval or receipts.

    quarantine_verified/marker_verified must be supplied by reviewed live
    verifiers before operational use. Injected callbacks are not independent
    host evidence. This function does not itself authorize attachment.
    """
    if quarantine_verified() is not True or marker_verified() is not True:
        raise ValueError("containment or manual marker not verified")
    if "nf_tables" not in _checked(read, ["iptables", "--version"]):
        raise ValueError("iptables-nft backend required")
    first = _checked(read, ["iptables", "-S"])
    snap, nets = observe(read, ids, readlink=readlink)
    second = _checked(read, ["iptables", "-S"])
    holder = snap["processes"][0]
    plan = planner.prepare(records=records, expected=expected, actual=snap["actual"],
                           networks=nets, interface=snap["holder_interface"], holder_pid=str(holder["pid"]),
                           holder_netns=holder["netns"], filter_before=first, filter_recheck=second)
    # Include backend process and never-started Gateway identity in the
    # immutable plan; the future adapter must rederive before every mutation.
    identity = json.loads(plan.identity_json)
    identity["endpoint_snapshot"] = snap
    plan = dataclasses.replace(plan, identity_json=json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False))
    again, _ = observe(read, ids, readlink=readlink)
    planner.check_baseline(plan, _checked(read, ["iptables", "-S"]))
    if again != snap or quarantine_verified() is not True or marker_verified() is not True:
        raise ValueError("plan evidence drifted")
    return plan


def filter_argv(plan, operation):
    """Return only an exact owned increment or inverse; no command execution."""
    identity = json.loads(plan.identity_json)
    rendered = candidate.render(identity["records"], identity["endpoints"], identity["endpoints"])
    if (plan.owned_chain != layout.CHAIN or plan.owned_chain != rendered["owned_chain"]
            or plan.owned_rules != tuple(tuple(rule) for rule in rendered["owned_chain_rules"])
            or plan.hook != tuple(rendered["docker_user_hook"])):
        raise ValueError("plan differs from reviewed renderer")
    if not isinstance(operation, tuple) or operation not in {op for pair in tx._operations(plan) for op in pair}:
        raise PermissionError("operation outside exact owned increments and inverses")
    return ("iptables", *operation)
