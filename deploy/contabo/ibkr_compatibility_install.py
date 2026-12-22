#!/usr/bin/env python3
"""Host adapter and tool for the compatibility installation (shipped DISABLED).

Ties the reviewed pieces to a real host: the read-only endpoint adapter, the scratch canonicalization, the independent guard
proof, the staged transaction (``ibkr_compatibility_transaction``) and the crash journal. It installs the three guard tables
and the owned ``OLBOS_IBKR_BRIDGE`` chain behind one ``DOCKER-USER`` hook, and it NEVER releases the quarantine, starts a
container, writes an approval or publishes a release receipt.

DISABLED IN THIS REVISION: ``LIVE_APPLY_ENABLED`` is False. It is the only lock on the live path (the command line cannot pass
``enabled``), so flipping it is a reviewed change that needs the owner's separate approval. With it False the tool plans and
prints the digest the owner would approve, and changes no live rule. Planning still creates private scratch files and
temporary network namespaces.

An install needs all of: root and the gate's lock; the quarantine verified present; the manual-start marker; the reviewed
destinations and endpoint inventory; a Gateway that is ``created`` and never started; a backend with broker writes and
execution off; guard tables that do not exist yet; an empty private journal directory; an owner activation file bound to the
sealed plan and the guard fingerprints; ``--execute`` and ``--confirm`` with the first twelve characters of the sealed digest.
A journal intent is made durable before each mutation and the verified result after it.

``--draft-activation PATH`` (a dry run only) writes a draft of the activation file for the owner to read and install; it never
writes under ``/etc/olbos``. A verified install also writes a review-only receipt draft, which grants nothing: publishing it
is a separate tool (``ibkr_compatibility_release_receipt``).
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import firewall_apply as fa
import gateway_start as gs
import gateway_startup_gate as gate
import ibkr_compatibility_adapter as adapter
import ibkr_compatibility_journal as journal
import ibkr_compatibility_nft as nft
import ibkr_compatibility_receipt as receipt
import ibkr_compatibility_scratch as scratch
import ibkr_compatibility_transaction as tx
import ibkr_pre_attach_quarantine as q
import quarantine_apply as qa
from ibkr_private_candidate import validate_private_networks

LIVE_APPLY_ENABLED = False     # reviewed change + the owner's separate approval required to flip; asserted by tests
ACTIVATION_FILE = "/etc/olbos/compatibility-activation"
RUN_DIR = "/run/olbos-compatibility"
JOURNAL_DIR = "/var/lib/olbos/compatibility-journal"
REVIEW_DIR = "/var/lib/olbos/compatibility-review"
FILE_NAMES = ("host.nft", "ns.nft", "undo-host.nft", "undo-ns.nft", "quarantine.nft")
_PID = re.compile(r"[1-9][0-9]{1,6}")


def _file_ok(path) -> bool:
    return isinstance(path, str) and os.path.dirname(path) == RUN_DIR and os.path.basename(path) in FILE_NAMES


def _nft_allowed(rest) -> bool:
    if (len(rest) == 3 and rest[:2] == ["-c", "-f"]) or (len(rest) == 2 and rest[0] == "-f"):
        return _file_ok(rest[-1])
    if rest == ["-j", "list", "tables"]:
        return True
    tables = nft.TABLES + qa.TABLES
    if len(rest) == 4 and rest[:2] == ["list", "table"]:
        return tuple(rest[2:]) in qa.TABLES
    return len(rest) == 5 and rest[:3] == ["-j", "list", "table"] and tuple(rest[3:]) in tables


def allowed(argv, plan=None) -> bool:
    """Exact templates. iptables writes exist only for the plan's own owned increments and their inverses."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return False
    if adapter.read_allowed(argv):
        return True
    if argv[0] == "nsenter":
        return (len(argv) > 5 and argv[1] == "-t" and _PID.fullmatch(argv[2]) is not None and int(argv[2]) > 1
                and argv[3] == "-n" and argv[4] == "nft" and _nft_allowed(argv[5:]))
    if argv[0] == "nft":
        return _nft_allowed(argv[1:])
    if argv[0] == "iptables" and plan is not None:
        return tuple(argv[1:]) in {op for pair in tx._operations(plan) for op in pair}
    if argv[0] == "unshare":
        return len(argv) == 7 and argv[1:6] == ["--net", "python3", "-I", "-c", qa.SCRATCH] and _file_ok(argv[6])
    return False


def run(argv, plan=None):
    if not allowed(argv, plan):
        raise PermissionError("command outside the exact templates")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, env=gate.SAFE_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(argv, 124, "", "")


def _ok(r) -> bool:
    return r is not None and r.returncode == 0


def bundle_path(journal_dir):
    """Beside the journal, not inside it: the journal refuses any file it did not write."""
    return journal_dir.rstrip("/") + ".bundle.json"


def write_bundle(path, plan, canonical, proof, approval):
    """Durable, exclusive record of what a recovery needs. Written before the first mutation; grants nothing."""
    body = {"schema": 1, "plan": dataclasses.asdict(plan), "canonical": canonical,
            "proof": dataclasses.asdict(proof), "activation": list(approval)}
    data = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    directory = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class HostOps:
    """The ``tx.Ops`` contract against a host. Every observation is fresh and raises on unreadable evidence."""

    def __init__(self, command, *, plan, canonical, proof, ids, quarantine_fp, run_dir, journal_fd, owner_uid, lstat,
                 activation_file, readlink, bundle=None):
        self.command, self.plan, self.canonical, self.proof, self.ids = command, plan, canonical, proof, ids
        self.quarantine_fp, self.run_dir, self.journal_fd = quarantine_fp, run_dir, journal_fd
        self.owner_uid, self.lstat, self.activation_file, self.readlink = owner_uid, lstat, activation_file, readlink
        self.identity = json.loads(plan.identity_json)
        self.bound, self.head, self.bundle = None, None, bundle

    # observations -----------------------------------------------------------
    def bound_digest(self) -> str:
        if gate._trusted_file(gate.MARKER, self.owner_uid, self.lstat) is not True:
            raise ValueError("manual-start marker not verified")
        snap, nets = adapter.observe(self.command, self.ids, readlink=self.readlink)
        actual = snap["actual"]
        if (snap != self.identity["endpoint_snapshot"]
                or validate_private_networks(actual["backend"], actual["gateway"], nets) != self.identity["network_evidence"]):
            raise ValueError("endpoint or network identity drifted")
        return tx.sealed_digest(self.plan, self.canonical)

    def quarantine_verified(self) -> bool:
        return qa.state(self.command, self.quarantine_fp) == "present"

    def recontain(self) -> bool:
        return qa._reinstall(self.command, self.run_dir, q.render(), self.quarantine_fp)

    def activation(self):
        return gs._activation(self.activation_file, self.owner_uid, self.lstat)

    def filter_snapshot(self) -> str:
        r = self.command(["iptables", "-S"])
        if not _ok(r) or not isinstance(r.stdout, str):
            raise ValueError("filter unreadable")
        return r.stdout

    def _guards(self):
        return nft.capture(self.plan, read=lambda argv, **_: self.command(argv), readlink=self.readlink)

    def guard_snapshot(self):
        docs = self._guards()
        nft.initial_absent(self.plan, self.proof, docs)
        return docs

    def guard_fingerprints(self) -> tuple:
        docs = self._guards()
        seen = nft._state(self.plan, self.proof, docs)          # refuses an unexpected or unowned table
        host = nft._combined([docs[k] for k in nft.HOST]) if seen[:2] != (None, None) else None
        namespace = nft._combined([docs[k] for k in nft.NS]) if seen[2] is not None else None
        return host, namespace

    # journal ----------------------------------------------------------------
    def _begin(self):
        if self.bound is None:
            approval = self.activation()
            self.bound = journal.binding(self.plan, self.canonical, self.proof, approval)
            write_bundle(self.bundle, self.plan, self.canonical, self.proof, approval)
            self.head = journal.append(self.journal_fd, self.bound, "0" * 64, "begin", 0)

    def _note(self, kind, phase):
        self.head = journal.append(self.journal_fd, self.bound, self.head, kind, phase)

    def _step(self, previous, target, argv, phase_now) -> bool:
        """Durable intent, one command, verified readback. An indeterminate readback leaves the intent pending."""
        self._note("intent", target)
        result = self.command(argv)
        now = phase_now()
        if now not in (previous, target):
            return False
        self._note("observed", now)
        return _ok(result) and now == target

    def _guard_phase(self) -> int:
        seen = nft._state(self.plan, self.proof, self._guards())
        return 0 if seen == (None, None, None) else 1 if seen[2] is None else 2

    def _namespace_prefix(self):
        pid = self.identity["holder_pid"]
        if self.readlink(f"/proc/{pid}/ns/net") != self.identity["holder_netns"]:
            raise ValueError("holder namespace identity changed")
        return ["nsenter", "-t", pid, "-n"]

    # mutations --------------------------------------------------------------
    def apply_guards(self, plan) -> bool:
        if plan != self.plan:
            return False
        prefix = self._namespace_prefix()
        host = fa._write(self.run_dir, "host.nft", plan.host_nft)
        namespace = fa._write(self.run_dir, "ns.nft", plan.namespace_nft)
        if not (_ok(self.command(["nft", "-c", "-f", host])) and _ok(self.command(prefix + ["nft", "-c", "-f", namespace]))):
            return False
        self._begin()
        if self.quarantine_verified() is not True or not self._step(0, 1, ["nft", "-f", host], self._guard_phase):
            return False
        if self.quarantine_verified() is not True:
            return False
        return self._step(1, 2, self._namespace_prefix() + ["nft", "-f", namespace], self._guard_phase)

    def restore_guards(self, snapshot, before, expected) -> bool:
        """Only the initial-absent case: delete exactly the tables that match the proof."""
        if before != (None, None) or any(v is not None for v in snapshot.values()) or expected != self.proof.combined:
            return False
        batches = nft.recovery_batches(self.plan, self.proof, self._guards())
        if not batches:
            return True
        self._begin()
        for scope, text in batches:
            if self.quarantine_verified() is not True:
                return False
            previous = self._guard_phase()
            prefix = self._namespace_prefix() if scope == "namespace" else []
            path = fa._write(self.run_dir, "undo-ns.nft" if scope == "namespace" else "undo-host.nft", text)
            if not self._step(previous, previous - 1, prefix + ["nft", "-f", path], self._guard_phase):
                return False
        return self._guard_phase() == 0

    def filter_op(self, argv) -> bool:
        command = list(adapter.filter_argv(self.plan, argv))
        forward = [op for op, _ in tx._operations(self.plan)]
        previous = tx._stage(self.plan, self.canonical, self.filter_snapshot())
        target = previous + 1 if argv in forward else previous - 1
        return self._step(previous + 2, target + 2, command,
                          lambda: tx._stage(self.plan, self.canonical, self.filter_snapshot()) + 2)


class Outcome:
    def __init__(self):
        self.lines, self.status = [], "refused"

    def say(self, text):
        self.lines.append(text)


def open_journal(directory, owner_uid):
    """The private journal directory, which must be empty: a leftover journal means an unreviewed earlier attempt."""
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    st = os.fstat(fd)
    if (st.st_uid != owner_uid or stat.S_IMODE(st.st_mode) != 0o700 or os.listdir(fd)
            or os.path.lexists(bundle_path(directory))):
        os.close(fd)
        raise ValueError("journal directory is not private and empty")
    return fd


def draft_activation(path, sealed, fingerprints, minutes, *, owner_uid, lstat, clock, activation_file=ACTIVATION_FILE):
    """Exclusively create a draft of the activation file. Installing it is the owner's approval and is never done here."""
    if type(minutes) is not int or not 1 <= minutes <= gs.MAX_VALIDITY_SECONDS // 60:
        raise ValueError("validity must be between 1 and 60 minutes")
    directory, name = os.path.split(os.path.realpath(path))
    official = os.path.dirname(os.path.realpath(activation_file))
    if directory == official or directory.startswith(official + os.sep) or name == os.path.basename(activation_file):
        raise ValueError("this tool never writes the activation file")
    if not gate._trusted_dir(directory, owner_uid, lstat):
        raise ValueError("draft directory must be owned by root and closed to group and others")
    expires = int(clock()) + minutes * 60
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, "w") as handle:
        handle.write(f"activate={tx.activation_digest(sealed, fingerprints, expires)}\nexpires={expires}\n")
    return expires


def review_draft(ops, plan, canonical, proof, result, review_dir, clock):
    """Write the review-only receipt draft from fresh observations. Returns its digest."""
    def observe():
        snap, _ = adapter.observe(ops.command, ops.ids, readlink=ops.readlink)
        return receipt.Observation(snap, ops.filter_snapshot(), ops._guards(), ops.quarantine_verified(),
                                   gate._trusted_file(gate.MARKER, ops.owner_uid, ops.lstat) is True, ops.activation())
    draft = receipt.build_draft(plan, canonical, proof, result, observe, clock=clock)
    os.makedirs(review_dir, mode=0o700, exist_ok=True)
    fd = os.open(review_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        return receipt.write_draft(fd, draft)
    finally:
        os.close(fd)


def install(command=run, *, records, expected, ids, execute=False, confirm="", enabled=None, clock=time.time,
            owner_uid=0, lstat=os.lstat, activation_file=ACTIVATION_FILE, readlink=os.readlink, run_dir=RUN_DIR,
            journal_dir=JOURNAL_DIR, scratch_run=subprocess.run, activation_draft=None, minutes=30,
            review_dir=REVIEW_DIR) -> Outcome:
    out, journal_fd, started = Outcome(), None, False
    try:
        enabled = LIVE_APPLY_ENABLED if enabled is None else enabled
        fa._prepare_dir(run_dir)
        quarantine_fp = qa.expected_fingerprint(command, fa._write(run_dir, "quarantine.nft", q.render()))
        if quarantine_fp is None:
            out.status = "check_failed"
            out.say("CHECK FAILED: the expected quarantine fingerprint could not be computed; nothing was changed")
            return out

        def read(argv):
            return command(argv)
        plan = adapter.initial_plan(
            read, records=records, expected=expected, ids=ids, readlink=readlink,
            quarantine_verified=lambda: qa.state(command, quarantine_fp) == "present",
            marker_verified=lambda: gate._trusted_file(gate.MARKER, owner_uid, lstat) is True)
        identity = json.loads(plan.identity_json)
        canonical = scratch.canonical_owned(identity["records"], identity["endpoints"], identity["endpoints"],
                                            run=scratch_run, readlink=readlink)
        proof = nft.expected_proof(plan, run=scratch_run, readlink=readlink)
        sealed = tx.sealed_digest(plan, canonical)
        out.say(f"sealed plan digest {sealed}")
        out.say(f"expected guard fingerprints host={proof.combined[0]} namespace={proof.combined[1]}")
        if not execute:
            out.status = "dry_run"
            out.say("DRY RUN: no live rule was changed.")
            if activation_draft is not None:
                expires = draft_activation(activation_draft, sealed, proof.combined, minutes, owner_uid=owner_uid,
                                           lstat=lstat, clock=clock, activation_file=activation_file)
                out.say(f"activation DRAFT written to {activation_draft}, expires at epoch {expires}; it approves nothing yet")
                out.say(f"after reading it, install it yourself: ln -T {activation_draft} {activation_file}")
            return out
        if not enabled:
            out.say("REFUSED: live apply is disabled in this revision (LIVE_APPLY_ENABLED is False); it needs the owner's separate approval")
            return out
        if confirm != sealed[:12]:
            out.say("REFUSED: --confirm does not match the sealed plan digest")
            return out

        def bound_command(argv):
            # The real runner needs the plan to authorise the owned iptables increments.
            return run(argv, plan) if command is run else command(argv)
        journal_fd = open_journal(journal_dir, owner_uid)
        ops = HostOps(bound_command, plan=plan, canonical=canonical, proof=proof, ids=ids, quarantine_fp=quarantine_fp,
                      run_dir=run_dir, journal_fd=journal_fd, owner_uid=owner_uid, lstat=lstat,
                      activation_file=activation_file, readlink=readlink, bundle=bundle_path(journal_dir))
        started = True
        result = tx.install(ops, plan, canonical, proof.combined, enabled=True, clock=clock)
        out.status = result.status
        out.say(f"{result.status}: {result.reason}")
        if result.status == "verified_quarantined":
            try:
                digest = review_draft(ops, plan, canonical, proof, result, review_dir, clock)
                out.say(f"review-only receipt draft {digest} written in {review_dir}; it grants nothing")
            except Exception as exc:                            # noqa: BLE001 - the verified install stands either way
                out.say(f"NO RECEIPT DRAFT ({type(exc).__name__}); release stays impossible; review by hand")
        return out
    except Exception as exc:                                    # noqa: BLE001 - the transaction contains its own failures
        if started:
            out.status = "containment_unverified"
            out.say(f"ERROR: {type(exc).__name__}; treat the firewall as UNKNOWN, attach and start nothing, and re-audit by hand")
        else:
            out.say(f"REFUSED: {type(exc).__name__}; no live rule was changed")
        return out
    finally:
        if journal_fd is not None:
            os.close(journal_fd)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--destinations", type=Path, required=True, help="reviewed destination records (JSON list)")
    ap.add_argument("--expected-inventory", type=Path, required=True, help='reviewed {"backend": {...}, "gateway": {...}} endpoints (JSON)')
    for name in ("holder-id", "backend-id", "gateway-id"):
        ap.add_argument(f"--{name}", required=True)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--confirm", default="")
    ap.add_argument("--draft-activation", help="dry run only: write a draft activation file to this new path")
    ap.add_argument("--minutes", type=int, default=30, help="validity of the drafted activation (1 to 60)")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    ids = {"holder_id": args.holder_id, "backend_id": args.backend_id, "gateway_id": args.gateway_id}
    if len(set(ids.values())) != 3 or not all(re.fullmatch(r"[0-9a-f]{64}", v) for v in ids.values()):
        print("refused: three distinct full 64-hex ids are required.", file=sys.stderr)
        return 2
    try:
        records = json.loads(args.destinations.read_text())
        expected = json.loads(args.expected_inventory.read_text())
    except (OSError, ValueError):
        print("refused: the reviewed inputs could not be read.", file=sys.stderr)
        return 2
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("refused: another gateway gate, audit, start or apply run holds the lock.", file=sys.stderr)
        return 2
    try:
        outcome = install(records=records, expected=expected, ids=ids, execute=args.execute, confirm=args.confirm,
                          activation_draft=args.draft_activation, minutes=args.minutes)
    finally:
        os.close(fd)
    print("\n".join(outcome.lines))
    return 0 if outcome.status in ("dry_run", "verified_quarantined") else 1


if __name__ == "__main__":
    sys.exit(main())
