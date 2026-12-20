#!/usr/bin/env python3
"""G4 real-host evidence: read-only kernel/Docker network facts that decide whether the private backend-to-Gateway path can work.

Why: PRIVATE_PATH_DESIGN.md records that an nft `accept` in the dedicated-bridge L2 table does not override other tables. If
br_netfilter is active, bridged IPv4 also traverses the inet `olbos_ibkr_guard` forward chain and Docker's own forward chains
(enable_icc=false), which drop it. The CI packet lab cannot show the Contabo host's state; this tool reports it.

Read-only: it reads a few /proc/sys/net/bridge files and /proc/modules, and runs exactly three fixed commands (docker version,
docker network inspect of the two dedicated networks, nft -j list tables). It prints fixed labels with values from small closed
sets only: no ids, addresses, environment or raw output. It changes and starts nothing and authorises nothing.

  python3 deploy/contabo/g4_host_netfacts.py      (run as root on the Contabo host; safe to run more than once)
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from ibkr_egress import BRIDGES, BROKER, EGRESS

SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
SYSCTLS = ("bridge-nf-call-iptables", "bridge-nf-call-ip6tables", "bridge-nf-call-arptables")
NET_FORMAT = "{{.Driver}} {{.Scope}} {{.Internal}} {{.EnableIPv6}} {{or (index .Options \"com.docker.network.bridge.name\") \"unset\"}} {{or (index .Options \"com.docker.network.bridge.enable_icc\") \"unset\"}} {{len .Containers}}"
VERSION = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}")
EXPECTED_TABLES = {("inet", "olbos_ibkr_guard"), ("bridge", "olbos_ibkr_l2")}


def allowed(argv):
    if argv == ["nft", "-j", "list", "tables"]:
        return True
    if argv[:3] != DOCKER:
        return False
    rest = argv[3:]
    return rest == ["version", "--format", "{{.Server.Version}}"] or (
        len(rest) == 5 and rest[:4] == ["network", "inspect", "-f", NET_FORMAT] and rest[4] in BRIDGES)


def run(argv):
    if not allowed(argv):
        raise PermissionError("command outside the exact read-only templates")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=30, env=SAFE_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(argv, 124, "", "")


def read_sysctl(name, root="/proc/sys/net/bridge"):
    """'0', '1', 'absent' (br_netfilter not loaded) or 'unreadable'. Never any other text."""
    path = Path(root) / name
    try:
        if not path.exists():
            return "absent"
        value = path.read_text().strip()
    except OSError:
        return "unreadable"
    return value if value in ("0", "1") else "unreadable"


def module_loaded(proc_modules="/proc/modules"):
    try:
        return any(line.split(" ", 1)[0] == "br_netfilter" for line in Path(proc_modules).read_text().splitlines())
    except OSError:
        return None


def network_facts(runner, name):
    r = runner(DOCKER + ["network", "inspect", "-f", NET_FORMAT, name])
    if r.returncode != 0:
        return None
    parts = r.stdout.split()
    if len(parts) != 7 or not parts[6].isdigit():
        return None
    driver, scope, internal, ipv6, bridge, icc, members = parts
    return {"driver": driver, "scope": scope, "internal": internal, "ipv6": ipv6, "bridge_name": bridge, "icc": icc,
            "members": int(members)}


def tables(runner):
    r = runner(["nft", "-j", "list", "tables"])
    if r.returncode != 0:
        return None
    try:
        items = [x["table"] for x in json.loads(r.stdout)["nftables"] if "table" in x]
        return {(t["family"], t["name"]) for t in items}
    except (ValueError, KeyError, TypeError):
        return None


def collect(runner=run, sysctl_root="/proc/sys/net/bridge", proc_modules="/proc/modules"):
    """Return (lines, verdict). Verdict is one of BLOCKED / UNKNOWN / NOT_SHOWN_TO_BLOCK; none authorises anything."""
    lines = []
    sysctls = {n: read_sysctl(n, sysctl_root) for n in SYSCTLS}
    loaded = module_loaded(proc_modules)
    for n, v in sysctls.items():
        lines.append(f"sysctl {n}={v}")
    lines.append(f"br_netfilter module loaded={'unknown' if loaded is None else str(loaded).lower()}")
    r = runner(DOCKER + ["version", "--format", "{{.Server.Version}}"])
    version = r.stdout.strip() if r.returncode == 0 and VERSION.fullmatch(r.stdout.strip()) else "unreadable"
    lines.append(f"docker server version={version}")
    nets = {}
    for name in (BROKER, EGRESS):
        facts = network_facts(runner, name)
        nets[name] = facts
        lines.append(f"network {BRIDGES[name]}: " + ("unreadable" if facts is None else
                     " ".join(f"{k}={v}" for k, v in facts.items())))
    seen = tables(runner)
    if seen is None:
        lines.append("nft tables: unreadable")
    else:
        for fam, nm in sorted(EXPECTED_TABLES):
            lines.append(f"nft table {fam} {nm}: {'present' if (fam, nm) in seen else 'absent'}")
    active = [v for v in sysctls.values() if v == "1"]
    unknown = [v for v in sysctls.values() if v == "unreadable"] or loaded is None
    if active:
        verdict = "BLOCKED"
    elif unknown:
        verdict = "UNKNOWN"
    else:
        verdict = "NOT_SHOWN_TO_BLOCK"
    return lines, verdict


MEANING = {
    "BLOCKED": "br_netfilter is applying iptables/nft forward rules to bridged traffic; the L2 accept rules alone cannot open the path. Needs a design decision, not a sysctl change on this shared host.",
    "UNKNOWN": "a required fact could not be read; the private path is not shown to work.",
    "NOT_SHOWN_TO_BLOCK": "br_netfilter is not applying forward rules to bridged traffic as read now. This is one fact, not proof the path works: Docker's rules, a later module load and a reboot are not covered.",
}


def main():
    import os
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    lines, verdict = collect()
    print("\n".join(lines))
    print(f"\nVERDICT: {verdict} - {MEANING[verdict]} Read-only; nothing was changed or started.")
    return 0 if verdict == "NOT_SHOWN_TO_BLOCK" else 1


if __name__ == "__main__":
    sys.exit(main())
