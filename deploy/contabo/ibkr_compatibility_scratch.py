"""Canonicalize the compatibility child chain in a disposable net namespace.

No CLI or live installation path. The only subprocess is an unshare child
with a fixed program; the child refuses the parent namespace or any nonempty
network/filter fixture before creating the single unreferenced chain.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys

import ibkr_br_netfilter_candidate as candidate
import ibkr_bridge_layout as layout

SAFE_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
SCRATCH = r"""
import json, os, subprocess, sys, tempfile
parent = sys.argv[1]
if os.readlink("/proc/self/ns/net") == parent:
    raise SystemExit("not a disposable namespace")
rules = json.load(sys.stdin)
if len(rules) != 3 or rules[-1] != ["-j", "DROP"]:
    raise SystemExit("unexpected candidate shape")
chain = "OLBOS_IBKR_BRIDGE"
with tempfile.TemporaryDirectory(prefix="olbos-filter-scratch-") as work:
    env = dict(os.environ, XTABLES_LOCKFILE=work + "/xtables.lock")
    def run(*args):
        return subprocess.run(args, check=True, capture_output=True, text=True,
                              timeout=5, env=env).stdout
    links = json.loads(run("ip", "-j", "link", "show"))
    if [link["ifname"] for link in links] != ["lo"]:
        raise SystemExit("unexpected scratch network")
    if "nf_tables" not in run("iptables", "--version"):
        raise SystemExit("iptables-nft required")
    if set(run("iptables", "-S").splitlines()) != {
            "-P INPUT ACCEPT", "-P FORWARD ACCEPT", "-P OUTPUT ACCEPT"}:
        raise SystemExit("unexpected scratch filter")
    run("iptables", "-N", chain)
    for rule in rules:
        run("iptables", "-A", chain, *rule)
    for rule in rules:
        run("iptables", "-C", chain, *rule)
    print(run("iptables", "-S", chain), end="")
"""
_VALUES = {"-i", "-o", "-s", "-d", "-p", "--physdev-in", "--physdev-out",
           "--sport", "--dport", "--ctstate", "--ctdir", "-j"}


def _semantic(tokens):
    """Compare only the exact supported match vocabulary, ignoring listing order."""
    fields, modules = {}, set()
    i = 0
    while i < len(tokens):
        name = tokens[i]
        i += 1
        if name == "--physdev-is-bridged":
            if name in fields:
                raise ValueError("duplicate match")
            fields[name] = True
            continue
        if name not in _VALUES and name != "-m" or i == len(tokens):
            raise ValueError("unexpected match syntax")
        value = tokens[i]
        i += 1
        if name == "-m":
            if value not in {"tcp", "physdev", "conntrack"} or value in modules:
                raise ValueError("unexpected module")
            modules.add(value)
            continue
        if name in fields:
            raise ValueError("duplicate match")
        if name in {"-s", "-d"}:
            value = str(ipaddress.IPv4Network(value, strict=True))
        elif name == "--ctstate":
            items = value.split(",")
            if len(items) != len(set(items)):
                raise ValueError("duplicate state")
            value = tuple(sorted(items))
        fields[name] = value
    # iptables inserts an explicit tcp match when canonicalizing a tcp port.
    # It must not add any other module or match.
    if fields.get("-p") == "tcp" and ("--sport" in fields or "--dport" in fields):
        modules.add("tcp")
    return fields, modules


def verify_canonical(rules, output):
    if not isinstance(output, str) or len(output) > 16384:
        raise ValueError("scratch output missing or oversized")
    lines = output.splitlines()
    if len(rules) != 3 or len(lines) != 4 or lines[0] != "-N " + layout.CHAIN:
        raise ValueError("unexpected scratch chain")
    for rule, line in zip(rules, lines[1:]):
        tokens = shlex.split(line)
        if tokens[:2] != ["-A", layout.CHAIN] or _semantic(tokens[2:]) != _semantic(rule):
            raise ValueError("canonical rule is not the rendered rule")
    return "\n".join(lines) + "\n"


def canonical_owned(records, expected, actual, *, run=subprocess.run, readlink=os.readlink):
    """Derive exact rules, use scratch only, then validate returned semantics.

    The injectable runner is for synthetic tests; do not use test doubles as
    installation evidence. This function does not install/approve anything.
    """
    rendered = candidate.render(records, expected, actual)
    if rendered["activation_authorized"] is not False or rendered["owned_chain"] != layout.CHAIN:
        raise ValueError("unexpected candidate")
    rules = rendered["owned_chain_rules"]
    parent = readlink("/proc/self/ns/net")
    if not isinstance(parent, str) or not re.fullmatch(r"net:\[[1-9][0-9]*\]", parent):
        raise ValueError("parent namespace unavailable")
    result = run(["unshare", "--net", "--", sys.executable, "-I", "-c", SCRATCH, parent],
                 input=json.dumps(rules), text=True, capture_output=True,
                 timeout=60, env=SAFE_ENV)
    if result.returncode != 0:
        raise ValueError("isolated canonicalization failed")
    return verify_canonical(rules, result.stdout)


def bind_scratch(plan, *, run=subprocess.run, readlink=os.readlink):
    """Return canonical chain and new digest for owner review, never approval."""
    identity = json.loads(plan.identity_json)
    endpoints, records = identity["endpoints"], identity["records"]
    rendered = candidate.render(records, endpoints, endpoints)
    if (tuple(tuple(r) for r in rendered["owned_chain_rules"]) != plan.owned_rules
            or tuple(rendered["docker_user_hook"]) != plan.hook
            or rendered["owned_chain"] != plan.owned_chain):
        raise ValueError("plan differs from candidate")
    owned = canonical_owned(records, endpoints, endpoints, run=run, readlink=readlink)
    digest = hashlib.sha256(("compatibility-scratch-v1|" + plan.digest + "|" + owned).encode()).hexdigest()
    return owned, digest
