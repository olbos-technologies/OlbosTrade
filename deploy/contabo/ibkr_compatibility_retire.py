#!/usr/bin/env python3
"""Remove an installed compatibility firewall whose endpoints no longer exist, under a verified quarantine.

``ibkr_compatibility_recover`` undoes an installation only while the very containers it was made for still exist and no other
application changed Docker's rules. Replacing the backend breaks both. This tool goes by what is installed instead: the owned chain and
its hook must equal the canonical text saved with the installation, and the guard tables must have exactly the saved fingerprints.
Anything unknown, partly different or unreadable is a refusal, never a deletion.

It refuses unless the quarantine is verified present (so nothing can pass while the guards are gone), the manual-start marker is
verified, and no Gateway container is running. It removes only: the one hook, the one owned chain, the two host guard tables and the
guard table in the holder's namespace. The quarantine is never touched and nothing is started.

The dry run prints a digest of the state it saw; ``--execute --confirm`` takes its first twelve characters. An interrupted run is
repeated: every state between two steps is recognised. On success the journal, bundle and review draft are renamed aside, kept as
evidence, so a new installation can start.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

import firewall_apply as fa
import gateway_startup_gate as gate
import ibkr_bridge_layout as layout
import ibkr_compatibility_install as inst
import ibkr_compatibility_receipt as receipt
import ibkr_compatibility_recover as rec
import ibkr_pre_attach_quarantine as q
import quarantine_apply as qa

HOOK = ["iptables", "-D", *layout.HOOK.split()[1:]]
FLUSH, DROP_CHAIN = ["iptables", "-F", layout.CHAIN], ["iptables", "-X", layout.CHAIN]
STATES = ("absent", "empty", "unhooked", "installed")         # of the owned chain, in removal order from right to left
UNDO = {"host": "".join(f"delete table {f} {n}\n" for f, n in fa.HOST_TABLES), "ns": "".join(f"delete table {f} {n}\n" for f, n in fa.NS_TABLES)}


def _state_argv(name):
    return gate.DOCKER + ["ps", "-a", "--no-trunc", "--filter", f"name=^/{name}$", "--format", "{{.ID}} {{.State}}"]


def allowed(argv) -> bool:
    if argv in (HOOK, FLUSH, DROP_CHAIN, _state_argv(gate.GATEWAY_NAME), _state_argv(gate.HOLDER_NAME)):
        return True
    if argv[:len(gate.DOCKER)] == gate.DOCKER:
        rest = argv[len(gate.DOCKER):]
        return len(rest) == 4 and rest[:3] == ["inspect", "-f", "{{.State.Pid}}"] and re.fullmatch(r"[0-9a-f]{64}", rest[3]) is not None
    return inst.allowed(argv)


def run(argv):
    if not allowed(argv):
        raise PermissionError("command outside the exact templates")
    return inst.subprocess.run(argv, capture_output=True, text=True, timeout=60, env=gate.SAFE_ENV)


def _text(command, argv) -> str:
    r = command(argv)
    if r is None or r.returncode != 0 or not isinstance(r.stdout, str):
        raise ValueError("a required read failed")
    return r.stdout


def _container(command, name):
    """(full id, state) of the one container with exactly this name, or None."""
    rows = [line.split() for line in _text(command, _state_argv(name)).splitlines() if line.strip()]
    if not rows:
        return None
    if len(rows) != 1 or len(rows[0]) != 2 or not re.fullmatch(r"[0-9a-f]{64}", rows[0][0]):
        raise ValueError("container state is ambiguous")
    return rows[0]


def _tables(command, prefix, tables, expected) -> bool:
    """True when all of these tables are installed exactly as recorded, False when none exists. Anything else raises."""
    listed = json.loads(_text(command, prefix + ["nft", "-j", "list", "tables"]))["nftables"]
    names = {(t["table"]["family"], t["table"]["name"]) for t in listed if "table" in t}
    present = [t for t in tables if t in names]
    if not present:
        return False
    docs = [json.loads(_text(command, prefix + ["nft", "-j", "list", "table", *t])) for t in present]
    if len(present) != len(tables) or gate._fingerprint_of(docs) != expected:
        raise ValueError("a guard table is not the installed one")
    return True


def observe(command, canonical, proof, pid):
    """({"chain", "host", "ns"}, the filter without our chain and hook)."""
    lines = _text(command, ["iptables", "-S"]).splitlines()
    owned = [x for x in lines if x == f"-N {layout.CHAIN}" or x.startswith(f"-A {layout.CHAIN} ")]
    user = [x for x in lines if x.startswith("-A DOCKER-USER ")]
    rest = [x for x in lines if x not in owned and x != layout.HOOK]
    if any(layout.CHAIN in x for x in rest) or lines.count(layout.HOOK) > 1 or (layout.HOOK in lines and user[0] != layout.HOOK):
        raise ValueError("an unknown rule refers to the owned chain")
    want = canonical.splitlines()
    chain = ("installed" if layout.HOOK in lines else "unhooked") if owned == want else None
    if chain is None and layout.HOOK not in lines:
        chain = {0: "absent", 1: "empty"}.get(len(owned))
    if chain is None or (chain == "empty" and owned != want[:1]):
        raise ValueError("the owned chain is not the installed one")
    prefix = ["nsenter", "-t", pid, "-n"]
    return {"chain": chain, "host": _tables(command, [], fa.HOST_TABLES, proof.combined[0]),
            "ns": _tables(command, prefix, fa.NS_TABLES, proof.combined[1])}, rest


def retire(command=run, *, execute=False, confirm="", owner_uid=0, lstat=os.lstat, run_dir=None, journal_dir=None, review_dir=None):
    out, started = inst.Outcome(), False
    try:
        run_dir, journal_dir = run_dir or inst.RUN_DIR, journal_dir or inst.JOURNAL_DIR
        draft = os.path.join(review_dir or inst.REVIEW_DIR, receipt.DRAFT_NAME)
        _plan, canonical, proof, _approval = rec.load_bundle(inst.bundle_path(journal_dir), owner_uid, lstat)
        fa._prepare_dir(run_dir)
        quarantine_fp = qa.expected_fingerprint(command, fa._write(run_dir, "quarantine.nft", q.render()))
        if quarantine_fp is None:
            raise ValueError("expected quarantine fingerprint unavailable")

        def contained():
            """Everything that must hold before each removal. Returns the holder's process id."""
            if qa.state(command, quarantine_fp) != "present":
                raise ValueError("the quarantine is not verified present")
            if gate._trusted_file(gate.MARKER, owner_uid, lstat) is not True:
                raise ValueError("the manual-start marker is not verified")
            gateway, holder = _container(command, gate.GATEWAY_NAME), _container(command, gate.HOLDER_NAME)
            if gateway is not None and gateway[1] not in ("created", "exited", "dead"):
                raise ValueError("a Gateway container is not stopped")
            if holder is None or holder[1] != "running":
                raise ValueError("the namespace holder is not running")
            pid = _text(command, gate.DOCKER + ["inspect", "-f", "{{.State.Pid}}", holder[0]]).strip()
            if not re.fullmatch(r"[1-9][0-9]{1,6}", pid):
                raise ValueError("the holder's process is unreadable")
            return pid

        pid = contained()
        state, rest = observe(command, canonical, proof, pid)
        digest = hashlib.sha256(json.dumps([state, rest, canonical, list(proof.combined), pid]).encode()).hexdigest()
        out.say(f"installed state: owned chain {state['chain']}, host tables {'present' if state['host'] else 'absent'}, "
                f"namespace table {'present' if state['ns'] else 'absent'}")
        out.say(f"state digest {digest}")
        if not execute:
            out.status = "dry_run"
            out.say("DRY RUN: nothing was changed.")
            return out
        if confirm != digest[:12]:
            out.say("REFUSED: --confirm does not match the state digest")
            return out
        steps = [("chain", "unhooked", HOOK)] if state["chain"] == "installed" else []
        steps += [("chain", "empty", FLUSH)] if state["chain"] in ("installed", "unhooked") else []
        steps += [("chain", "absent", DROP_CHAIN)] if state["chain"] != "absent" else []
        steps += [("host", False, None)] if state["host"] else []
        steps += [("ns", False, None)] if state["ns"] else []
        for key, target, argv in steps:
            if contained() != pid or observe(command, canonical, proof, pid) != (state, rest):
                raise ValueError("the state changed between two steps")
            if argv is None:
                path = fa._write(run_dir, f"undo-{key}.nft", UNDO[key])
                argv = (["nsenter", "-t", pid, "-n"] if key == "ns" else []) + ["nft", "-f", path]
            started = True
            command(argv)                                       # judged by the read below, not by its return code
            state = {**state, key: target}
            if observe(command, canonical, proof, pid) != (state, rest):
                raise ValueError("a removal could not be verified")
        if contained() != pid or state != {"chain": "absent", "host": False, "ns": False}:
            raise ValueError("final state not verified")
        started = True
        records = (draft, journal_dir.rstrip("/"), inst.bundle_path(journal_dir))        # the bundle last: without it no re-run is possible
        # The same installed state gives the same digest, so an earlier retirement may already have used this name.
        suffix = next(s for s in (f".retired-{digest[:12]}" + (f".{n}" if n else "") for n in range(1000))
                      if not any(os.path.lexists(path + s) for path in records))
        for path in records:
            if os.path.lexists(path):
                os.rename(path, path + suffix)
        out.status = "retired_quarantined"
        out.say(f"retired_quarantined: the installed firewall is gone, the quarantine is still in place; records kept as *{suffix}")
        return out
    except Exception as exc:                                    # noqa: BLE001 - stop where we are; a repeat recognises the state
        out.say(f"{'STOPPED' if started else 'REFUSED'}: {type(exc).__name__}: {exc if isinstance(exc, ValueError) else ''}")
        if started:
            out.status = "retire_unverified"
            out.say("The quarantine was in place before every step. Attach and start nothing; run the dry run again.")
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--confirm", default="")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("refused: another gateway gate, audit, start or apply run holds the lock.", file=sys.stderr)
        return 2
    try:
        outcome = retire(execute=args.execute, confirm=args.confirm)
    finally:
        os.close(fd)
    print("\n".join(outcome.lines))
    return 0 if outcome.status in ("dry_run", "retired_quarantined") else 1


if __name__ == "__main__":
    sys.exit(main())
