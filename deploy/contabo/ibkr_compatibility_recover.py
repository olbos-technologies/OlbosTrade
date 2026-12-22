#!/usr/bin/env python3
"""Roll back a compatibility installation from its crash journal (shipped DISABLED).

Reads the journal and the plan bundle ``ibkr_compatibility_install`` saved before its first change, classifies the live state
against them, and removes ONLY the owned filter increments and guard tables, in exact reverse order, journalling each step.
It never installs anything, never touches or releases the quarantine and never starts a container. It can also undo a
verified installation that was never released; that is the same rollback.

It refuses unless the quarantine and the manual-start marker are verified, the endpoints still equal the plan's, and the live
state is at a boundary the journal recorded. After a reboot or a restarted holder it refuses: review by hand.

``--execute`` needs ``--confirm`` with the first twelve characters of the journal head it prints. On success the journal and
bundle are renamed aside (kept as evidence) so a new install can start.

DISABLED IN THIS REVISION: ``ibkr_compatibility_journal.LIVE_RECOVERY_ENABLED`` is False, and the command line cannot pass
``enabled``; flipping it is a reviewed change that needs the owner's separate approval. With it False this only classifies.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys

import firewall_apply as fa
import gateway_startup_gate as gate
import ibkr_compatibility_adapter as adapter
import ibkr_compatibility_install as inst
import ibkr_compatibility_journal as journal
import ibkr_compatibility_nft as nft
import ibkr_compatibility_plan as planner
import ibkr_compatibility_transaction as tx
import ibkr_pre_attach_quarantine as q
import quarantine_apply as qa

MAX_BUNDLE = 262144


def load_bundle(path, owner_uid, lstat):
    raw = gate._bounded_trusted_bytes(path, owner_uid, lstat, limit=MAX_BUNDLE, private=True)
    if raw is None:
        raise ValueError("plan bundle is not a stable private root-owned file")
    body = json.loads(raw)
    if not isinstance(body, dict) or set(body) != {"schema", "plan", "canonical", "proof", "activation"} or body["schema"] != 1:
        raise ValueError("unexpected bundle")
    p, g = body["plan"], body["proof"]
    plan = planner.CompatibilityPlan(
        p["host_nft"], p["namespace_nft"], tuple(p["filter_baseline"]), p["owned_chain"],
        tuple(tuple(r) for r in p["owned_rules"]), tuple(p["hook"]), p["identity_json"])
    proof = nft.GuardProof(g["plan_digest"], tuple(g["per_table"]), tuple(g["combined"]))
    return plan, body["canonical"], proof, tuple(body["activation"])


def _open_existing(directory, owner_uid):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    st = os.fstat(fd)
    if st.st_uid != owner_uid or stat.S_IMODE(st.st_mode) != 0o700:
        os.close(fd)
        raise ValueError("journal directory is not private")
    return fd


def recover(command=inst.run, *, execute=False, confirm="", enabled=None, owner_uid=0, lstat=os.lstat, readlink=os.readlink,
            run_dir=None, journal_dir=None) -> inst.Outcome:
    out, fd, started = inst.Outcome(), None, False
    try:
        enabled = journal.LIVE_RECOVERY_ENABLED if enabled is None else enabled
        run_dir = inst.RUN_DIR if run_dir is None else run_dir
        journal_dir = inst.JOURNAL_DIR if journal_dir is None else journal_dir
        plan, canonical, proof, approval = load_bundle(inst.bundle_path(journal_dir), owner_uid, lstat)
        # binding() re-checks the plan against the renderer, the proof and the approval; replay() then requires every record to carry it.
        bound = journal.binding(plan, canonical, proof, approval)
        fd = _open_existing(journal_dir, owner_uid)
        records = journal.read_records(fd, bound)
        head = journal.replay(records, bound).head
        identity = json.loads(plan.identity_json)
        snap = identity["endpoint_snapshot"]
        ids = {"holder_id": snap["processes"][0]["id"], "backend_id": snap["processes"][1]["id"], "gateway_id": snap["gateway_id"]}
        fa._prepare_dir(run_dir)
        quarantine_fp = qa.expected_fingerprint(command, fa._write(run_dir, "quarantine.nft", q.render()))
        if quarantine_fp is None:
            raise ValueError("expected quarantine fingerprint unavailable")

        def bound_command(argv):
            return inst.run(argv, plan) if command is inst.run else command(argv)
        ops = inst.HostOps(bound_command, plan=plan, canonical=canonical, proof=proof, ids=ids, quarantine_fp=quarantine_fp,
                           run_dir=run_dir, journal_fd=fd, owner_uid=owner_uid, lstat=lstat, activation_file=None,
                           readlink=readlink)

        def observe():
            live, _ = adapter.observe(ops.command, ids, readlink=readlink)
            return journal.LiveEvidence(live, ops.filter_snapshot(), ops._guards(), ops.quarantine_verified(),
                                        gate._trusted_file(gate.MARKER, owner_uid, lstat) is True)
        phase = journal.classify(records, plan, canonical, proof, approval, observe)
        out.say(f"journal head {head}")
        out.say(f"live state is at recorded phase {phase} of {journal.LAST}; {phase} step(s) to undo")
        if not execute:
            out.status = "dry_run"
            out.say("DRY RUN: nothing was changed.")
            return out
        if not enabled:
            out.say("REFUSED: recovery is disabled in this revision (LIVE_RECOVERY_ENABLED is False); it needs the owner's separate approval")
            return out
        if confirm != head[:12]:
            out.say("REFUSED: --confirm does not match the journal head")
            return out
        ops.bound, ops.head = bound, head
        started = True
        ops.head = journal.append(fd, bound, ops.head, "recover", phase)
        operations = tx._operations(plan)
        for stage in range(phase - 2, 0, -1):
            if ops.quarantine_verified() is not True or ops.bound_digest() != tx.sealed_digest(plan, canonical):
                raise ValueError("containment or identity changed")
            if ops.filter_op(operations[stage - 1][1]) is not True:
                raise ValueError("inverse filter operation not verified")
        if ops.quarantine_verified() is not True or ops.bound_digest() != tx.sealed_digest(plan, canonical):
            raise ValueError("containment or identity changed")
        planner.check_rollback(plan, ops.filter_snapshot())
        if phase and ops.restore_guards({}, (None, None), proof.combined) is not True:
            raise ValueError("guard removal not verified")
        if ops.guard_fingerprints() != (None, None) or ops.quarantine_verified() is not True:
            raise ValueError("final state not verified")
        suffix = f".recovered-{ops.head[:12]}"
        os.rename(journal_dir, journal_dir.rstrip("/") + suffix)
        os.rename(inst.bundle_path(journal_dir), inst.bundle_path(journal_dir) + suffix)
        out.status = "recovered_quarantined"
        out.say(f"rolled back to the exact baseline; quarantine retained; journal kept as *{suffix}")
        return out
    except Exception as exc:                                    # noqa: BLE001 - stop where we are; the journal records it
        if started:
            out.status = "recovery_unverified"
            out.say(f"ERROR: {type(exc).__name__}; stopped. Attach and start nothing; run a dry run again or review by hand.")
        else:
            out.say(f"REFUSED: {type(exc).__name__}; no live rule was changed")
        return out
    finally:
        if fd is not None:
            os.close(fd)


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
        outcome = recover(execute=args.execute, confirm=args.confirm)
    finally:
        os.close(fd)
    print("\n".join(outcome.lines))
    return 0 if outcome.status in ("dry_run", "recovered_quarantined") else 1


if __name__ == "__main__":
    sys.exit(main())
