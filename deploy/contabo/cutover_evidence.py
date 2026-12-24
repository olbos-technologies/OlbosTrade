#!/usr/bin/env python3
"""Assemble the evidence file ``cutover_gate.py`` judges, from the saved outputs of the reviewed tools. Changes nothing on any host.

It only copies: a missing, malformed or ambiguous input is a refusal, never a default, and the gate alone judges the result.

* ``attest``: shows each protective stop in a Contabo read; the owner checks each one in TWS or the IBKR portal and confirms it by typing
  its number. Writes the attestation that ``read-reconciliation.sh contabo-2 <file>`` sends (valid for 15 minutes).
* ``assemble``: joins the three reads, the startup gate's saved output, the install and release outputs, the approved policy, the
  owner's rehearsal record and destination check with two live read-only facts (the backend's write guard, the accepted management set).

The attestation and evidence hold order identifiers and an account suffix: both are written 0600, never overwritten, never printed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import cutover_gate as cg
import gateway_startup_gate as gate

HEX = r"[0-9a-f]{64}"
RELEASE_PREFIX = "release evidence: "                      # quarantine_apply.EVIDENCE_PREFIX; a test keeps them equal
REHEARSAL_KEYS = {"completed_at", "restore_verified", "rollback_verified", "backup_verified", "hetzner_unchanged"}
STABLE = "identities and digests are identical across two consecutive runs"
MIN_GATE_CHECKS = 30                                       # a truncated paste must not read as "no failures"
GUARD = ("import json, os; from app.broker.write_guard import writes_enabled; "
         "print(json.dumps({'writes_enabled': writes_enabled(), 'marker_present': os.path.exists('/host-olbos/gateway-manual-start')}))")


class Refused(Exception):
    pass


def need(condition, why: str) -> None:
    if not condition:
        raise Refused(why)


def load(path, what: str):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise Refused(f"{what}: the file could not be read as JSON") from None


def text_of(path, what: str) -> str:
    try:
        return Path(path).read_text()
    except (OSError, ValueError):
        raise Refused(f"{what}: the file could not be read") from None


def read_of(path, what: str) -> dict:
    """What ``read-reconciliation.sh`` saved: {"verdict": …, "read_at": …}."""
    doc = load(path, what)
    need(isinstance(doc, dict) and set(doc) == {"verdict", "read_at"} and isinstance(doc["verdict"], dict), f"{what}: not a saved reconciliation read")
    need(doc["verdict"].get("authoritative") is True, f"{what}: the read is not authoritative")
    return doc


def write_private(path, doc) -> None:
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise Refused("the output file already exists or cannot be created; choose a new name") from None
    with os.fdopen(fd, "w") as handle:
        json.dump(doc, handle, sort_keys=True)


def attest(read: dict, by: str, ask=input, clock=time.time) -> dict:
    """The owner's own confirmation, one stop at a time. Anything but the exact number refuses the whole attestation."""
    checklist = read["verdict"].get("checklist")
    need(isinstance(checklist, dict) and checklist.get("available") is True, "the read has no checklist to attest")
    need(checklist.get("fingerprint") == read["verdict"].get("fingerprint"), "the checklist is not for this read")
    orders = checklist.get("orders")
    need(isinstance(orders, list) and orders, "the checklist holds no protective stop")
    need(all(isinstance(o.get("perm_id"), int) and o["perm_id"] > 0 for o in orders), "a stop has no permanent id")
    print("For each stop, look at it in TWS or the IBKR portal. Confirm only if it is transmitted (not held or saved as a draft)")
    print("and has no start or stop time set. Change nothing. Anything unclear: press Enter, which stops here.")
    out = []
    for n, o in enumerate(orders, 1):
        print(f"  [{n}/{len(orders)}] {o['symbol']} {o['action']} {o['order_type']} qty {o['remaining']:g} stop {o['stop_price']} {o['tif']} {o['status']}")
        need(ask(f"  type {n} to confirm: ").strip() == str(n), "not confirmed; no attestation was written")
        out.append({"perm_id": o["perm_id"], "transmitted": True, "no_active_time_window": True})
    return {"fingerprint": checklist["fingerprint"], "attested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock())),
            "attested_by": by, "orders": out}


def gate_problems(text: str) -> list[str]:
    """Failed checks in a saved ``gateway_startup_gate.py gate`` output, excluding its own unconditional last check."""
    lines = [ln.strip() for ln in text.splitlines()]
    failed = [ln[7:] for ln in lines if ln.startswith("[FAIL] ")]
    passed = [ln[7:] for ln in lines if ln.startswith("[PASS] ")]
    own = [f for f in failed if f.startswith(gate.START_LABEL)]
    need(sum(ln.startswith("GATE: REFUSED.") for ln in lines) == 1 and len(own) == 1, "startup gate: not one complete `gate` output")
    need(len(passed) + len(failed) >= MIN_GATE_CHECKS and any(p.startswith(STABLE) for p in passed + failed), "startup gate: the output is incomplete")
    return [f for f in failed if not f.startswith(gate.START_LABEL)]


def one(pattern: str, text: str, what: str):
    found = re.findall(pattern, text, re.M)
    need(len(found) == 1, f"{what}: expected exactly one matching line, found {len(found)}")
    return found[0]


def firewall(install: str, release: str) -> dict:
    """The compatibility install's own result and fingerprints, with the release tool's record."""
    host, namespace = one(rf"^\s*expected guard fingerprints host=({HEX}) namespace=({HEX})\s*$", install, "install output")
    one(r"^\s*(verified_quarantined): ", install, "install output")
    try:
        record = json.loads(one(rf"^\s*{RELEASE_PREFIX}(\{{.*\}})\s*$", release, "release output"))
    except ValueError:
        raise Refused("release output: the evidence line is not valid JSON") from None
    return {"status": "verified_quarantined", "host": host, "namespace": namespace, "release": record}


def write_guard(backend: str, run=subprocess.run) -> dict:
    need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", backend or "") is not None, "backend: not a container name")
    try:
        done = run([*gate.DOCKER, "exec", backend, "python3", "-c", GUARD], capture_output=True, text=True, timeout=60, env=gate.SAFE_ENV)
        doc = json.loads(done.stdout) if done.returncode == 0 else None
    except (subprocess.SubprocessError, OSError, ValueError):
        doc = None
    need(isinstance(doc, dict) and set(doc) == {"writes_enabled", "marker_present"}, "backend: its write guard could not be read")
    return doc


def management() -> str:
    """The accepted set as the audit computes it now; a failing audit is a refusal."""
    result = gate.audit(**gate.management_kwargs())
    need(not result.failed, "the startup-bypass audit does not pass now")
    return result.management


def assemble(*, hetzner, contabo_1, contabo_2, gate_output, install_output, release_output, policy, rehearsal, g2_reverified_at,
             guard: dict, accepted: str, clock=time.time) -> dict:
    hz, first, second = read_of(hetzner, "Hetzner read"), read_of(contabo_1, "first Contabo read"), read_of(contabo_2, "second Contabo read")
    approved = gate._approved(text_of(policy, "approved policy"))
    need(approved is not None, "approved policy: not two exact fingerprint lines")
    record = load(rehearsal, "rehearsal record")
    need(isinstance(record, dict) and set(record) == REHEARSAL_KEYS, "rehearsal record: unexpected fields")
    destinations = load(cg.G2_FILE, "destination record")
    return {"schema": 1, "captured_at": int(clock()), "expected_account_suffix": hz["verdict"].get("account_suffix"),
            "hetzner": hz, "contabo": {"session": "contabo_gateway", "reads": [first, second]},
            "order_screen": second["verdict"].get("order_screen"), "attestation": second["verdict"].get("protection"),
            "startup_gate": {"problems": gate_problems(text_of(gate_output, "startup gate")), "management": accepted},
            "firewall": firewall(text_of(install_output, "install output"), text_of(release_output, "release output")),
            "approved_policy": approved, "write_guard": guard, "rehearsal": record,
            "g2": {"record_sha256": hashlib.sha256(cg.G2_FILE.read_bytes()).hexdigest(), "reverified_at": g2_reverified_at,
                   "addresses": [d["ipv4"] for d in destinations]}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    a = sub.add_parser("attest")
    a.add_argument("--read", required=True)
    a.add_argument("--by", default="owner")
    a.add_argument("--out", required=True)
    b = sub.add_parser("assemble")
    for name in ("hetzner", "contabo-1", "contabo-2", "gate-output", "install-output", "release-output", "rehearsal", "backend", "out"):
        b.add_argument(f"--{name}", required=True)
    b.add_argument("--policy", default=gate.APPROVED_POLICY)
    b.add_argument("--g2-reverified-at", type=int, required=True, help="epoch seconds when the owner re-verified the destination")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    try:
        if args.command == "attest":
            write_private(args.out, attest(read_of(args.read, "Contabo read"), args.by))
            print(f"attestation written to {args.out}; it is valid for 15 minutes")
            return 0
        fd = gate.locked()
        try:
            accepted = management()
        finally:
            os.close(fd)
        doc = assemble(hetzner=args.hetzner, contabo_1=args.contabo_1, contabo_2=args.contabo_2, gate_output=args.gate_output,
                       install_output=args.install_output, release_output=args.release_output, policy=args.policy, rehearsal=args.rehearsal,
                       g2_reverified_at=args.g2_reverified_at, guard=write_guard(args.backend), accepted=accepted)
        write_private(args.out, doc)
        print(f"evidence written to {args.out}; it proves nothing until cutover_gate.py judges it, within 15 minutes")
        return 0
    except Refused as exc:
        print(f"REFUSED: {exc}")
    except (gate.GateBusy, OSError):
        print("REFUSED: another gateway tool holds the lock, or a file could not be used")
    return 1


if __name__ == "__main__":
    sys.exit(main())
