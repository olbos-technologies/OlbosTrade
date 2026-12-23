#!/usr/bin/env python3
"""Read-only check before each create or start in the holder-only procedure.

``pin`` records the two existing dedicated networks (identity and subnet) once, after the owner has reviewed them. ``check`` then
requires, at that moment: the quarantine verified; both networks still the reviewed configuration, identity and subnet; and
neither with any member (a created container is not listed until it runs, so both stages of this procedure expect none).
Anything unreadable or different exits non-zero. It changes no rule, network or container; ``pin`` writes only its own new file.
The check narrows the window before the next command; it is not atomic with it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

import gateway_startup_gate as gate
import ibkr_egress
import quarantine_apply as qa

PIN = "/root/olbos-holder-network-pin.json"
NETWORKS = (ibkr_egress.BROKER, ibkr_egress.EGRESS)
_FULL = re.compile(r"[0-9a-f]{64}")


def observe(read) -> dict:
    """{name: {"id", "subnet"}} for two reviewed, empty, distinct networks; raises otherwise."""
    nets = []
    for name in NETWORKS:
        result = read(gate.DOCKER + ["network", "inspect", name])
        data = json.loads(result.stdout) if result.returncode == 0 else None
        if not (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict) and data[0].get("Name") == name):
            raise ValueError("network unreadable")
        nets.append(data[0])
    ibkr_egress.validate_network_configs(nets)
    seen = {}
    for name, net in zip(NETWORKS, nets):
        if net["Containers"] not in (None, {}) or not isinstance(net["Id"], str) or not _FULL.fullmatch(net["Id"]):
            raise ValueError("network has members or no identity")
        seen[name] = {"id": net["Id"], "subnet": net["IPAM"]["Config"][0]["Subnet"]}
    if len({n["id"] for n in seen.values()}) != len(NETWORKS):
        raise ValueError("networks are not distinct")
    return seen


def run_check(command, *, read=qa.run, status=qa.status, pin=PIN, owner_uid=0, lstat=os.lstat, say=print) -> int:
    try:
        if status()[-1] != "RESULT: verified_present":
            say("STOP: quarantine not verified")
            return 1
        seen = observe(read)
        if command == "pin":
            fd = os.open(pin, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
            with os.fdopen(fd, "w") as handle:
                json.dump(seen, handle, sort_keys=True)
            for name, facts in seen.items():
                say(f"pinned {name} id={facts['id'][:12]} subnet={facts['subnet']}")
            return 0
        raw = gate._bounded_trusted_bytes(pin, owner_uid, lstat, private=True)
        if raw is None or json.loads(raw) != seen:
            say("STOP: the networks are not the pinned ones (or there is no trusted pin)")
            return 1
        say("quarantine verified; both pinned networks unchanged and empty")
        return 0
    except Exception as exc:                                      # noqa: BLE001 - any doubt is a stop
        say(f"STOP: {type(exc).__name__}; create and start nothing")
        return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["pin", "check"])
    ap.add_argument("--pin", default=PIN)
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    return run_check(args.command, pin=args.pin)


if __name__ == "__main__":
    sys.exit(main())
