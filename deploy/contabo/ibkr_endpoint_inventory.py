#!/usr/bin/env python3
"""Read-only: write the live backend/holder endpoint inventory the compatibility install takes as ``--expected-inventory``.

It collects the same way the install does (read twice from Docker and the kernel), refuses an unreviewed topology, and writes
the result to a NEW file. The file is what the owner REVIEWS: it approves nothing, and the install still compares it with a
fresh live read. It changes no rule, container or network.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

import firewall_apply as fa
import gateway_startup_gate as gate
import ibkr_compatibility_adapter as adapter
import ibkr_egress
import ibkr_private_path

_FULL = re.compile(r"[0-9a-f]{64}")


def collect(read, holder_id: str, backend_id: str) -> dict:
    """``{"backend": {...}, "gateway": {...}}`` for the running holder and backend; raises on anything unreviewed."""
    if not (_FULL.fullmatch(holder_id) and _FULL.fullmatch(backend_id)) or holder_id == backend_id:
        raise ValueError("two distinct full container ids required")
    result = read(gate.DOCKER + ["inspect", "--type", "container", holder_id])
    data = json.loads(result.stdout) if result.returncode == 0 else None
    if not (isinstance(data, list) and len(data) == 1 and data[0].get("Id") == holder_id):
        raise ValueError("holder unreadable")
    network_id = data[0]["NetworkSettings"]["Networks"][ibkr_egress.BROKER]["NetworkID"]
    if not _FULL.fullmatch(network_id):
        raise ValueError("broker network identity unreadable")
    actual, pid, _interface = fa.collect_actual(read, network_id, backend_id, holder_id)
    fa.collect_network_evidence(read, actual, holder_id, pid)        # reviewed networks, exact members, restart policy "no"
    ibkr_private_path.inventory(actual, actual)
    return actual


def write(path: str, inventory: dict, *, owner_uid: int, lstat) -> None:
    directory = os.path.dirname(os.path.realpath(path))
    if not gate._trusted_dir(directory, owner_uid, lstat):
        raise ValueError("output directory must be owned by root and closed to group and others")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(inventory, handle, indent=2, sort_keys=True)
        handle.write("\n")


def run(holder_id, backend_id, out, *, read=adapter.read_command, owner_uid=0, lstat=os.lstat, say=print) -> int:
    try:
        inventory = collect(read, holder_id, backend_id)
        write(out, inventory, owner_uid=owner_uid, lstat=lstat)
    except Exception as exc:                                      # noqa: BLE001 - any doubt writes nothing usable
        say(f"REFUSED: {type(exc).__name__}; no inventory was written")
        return 1
    for role, endpoint in sorted(inventory.items()):
        say(f"{role}: ip={endpoint['ip']} mac={endpoint['mac']} veth={endpoint['veth']} container={endpoint['id'][:12]}")
    say(f"written to {out}; review it before passing it to the install. It approves nothing.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--holder-id", required=True)
    ap.add_argument("--backend-id", required=True)
    ap.add_argument("--out", required=True, help="a new file in a root-only directory")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    return run(args.holder_id, args.backend_id, args.out)


if __name__ == "__main__":
    sys.exit(main())
