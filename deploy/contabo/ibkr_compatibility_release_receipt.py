#!/usr/bin/env python3
"""Publish the reviewed compatibility receipt that quarantine release reads (shipped DISABLED).

Input is the review-only draft written by a verified ``ibkr_compatibility_install`` run. The owner reads it and passes the first
twelve characters of its SHA-256 as ``--confirm``. Before anything is written the live host must still equal the draft:
endpoint identities, the filter layout, both guard fingerprints, the quarantine and the manual-start marker.

It then creates, without ever overwriting, the filter baseline, the owned-chain record and, LAST, the endpoint binding
(release refuses until all three exist). It never writes the approved-policy fingerprints (it prints them for the owner to
record by a separate act), never releases the quarantine and never starts a container.

ENABLED FOR THE CUTOVER (``ibkr_compatibility_receipt.PUBLICATION_ENABLED``). Without ``--execute`` this only checks.
A partial publication is left in place (release stays impossible without the binding) and needs review by hand.

``--rebind-gateway NEW`` only writes a second review draft: the same one with the Gateway id replaced, for a Gateway container that
had to be recreated behind unchanged guards. It approves nothing; publishing it runs every live check above against the new id.
With ``--accept-docker-changes`` it also replaces the filter baseline when only Docker's own chains changed (another application's
network was added or removed), and prints every changed rule for the owner to read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path

import firewall_apply as fa
import gateway_startup_gate as gate
import ibkr_bridge_layout as layout
import ibkr_compatibility_install as inst
import ibkr_compatibility_receipt as receipt
import ibkr_pre_attach_quarantine as q
import quarantine_apply as qa

BODY = {"schema", "status", "plan_digest", "sealed_digest", "activation_digest", "activation_expires",
        "quarantine_retained", "fields"}
FIELDS = {"filter_baseline", "filter_owned", "endpoint_binding", "policy_fingerprints"}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def load_draft(path, owner_uid, lstat):
    raw = gate._bounded_trusted_bytes(path, owner_uid, lstat, limit=receipt.MAX_DRAFT, private=True)
    if raw is None:
        raise ValueError("draft is not a stable private root-owned file")
    body = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(body, dict) or set(body) != BODY or body["schema"] != 1
            or body["status"] != "review_only_not_approval" or body["quarantine_retained"] is not True
            or not isinstance(body["fields"], dict) or set(body["fields"]) != FIELDS
            or not all(isinstance(v, str) and len(v.encode()) <= receipt.MAX_FIELD for v in body["fields"].values())):
        raise ValueError("not a review draft")
    return body["fields"], hashlib.sha256(raw).hexdigest()


def check_live(command, fields, ids, quarantine_fp, *, owner_uid, lstat, readlink):
    """Raise unless the live host still equals the draft. Returns the two guard fingerprints."""
    binding = json.loads(fields["endpoint_binding"], object_pairs_hook=_unique)
    host, namespace = binding["host"], binding["namespace"]
    if fields["policy_fingerprints"] != f"host={host}\nnamespace={namespace}\n":
        raise ValueError("draft fingerprints disagree")
    if qa.state(command, quarantine_fp) != "present":
        raise ValueError("quarantine not verified")
    if gate._trusted_file(gate.MARKER, owner_uid, lstat) is not True:
        raise ValueError("manual-start marker not verified")
    live = qa.endpoint_snapshot(command, ids, host, namespace, binding["filter_layout"], readlink=readlink)
    if live != binding:
        raise ValueError("endpoint identity drifted")
    observed = command(["iptables", "-S"])
    if observed.returncode != 0 or layout.verify_installed(
            fields["filter_baseline"], observed.stdout, fields["filter_owned"]) != binding["filter_layout"]:
        raise ValueError("filter layout drifted")
    if fa.fingerprints(command, str(binding["processes"][0]["pid"])) != (host, namespace):
        raise ValueError("guard fingerprints drifted")
    return host, namespace


def _create(path, text, owner_uid, lstat):
    """Durable 0400 file that appears complete or not at all, and never replaces anything."""
    directory, name = os.path.split(path)
    if not gate._trusted_dir(directory, owner_uid, lstat):
        raise ValueError("target directory is not trusted")
    temporary = os.path.join(directory, f".{name}.{secrets.token_hex(8)}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path, follow_symlinks=False)
    finally:
        os.unlink(temporary)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(command=inst.run, *, draft, ids, confirm="", execute=False, enabled=None, owner_uid=0, lstat=os.lstat,
            readlink=os.readlink, run_dir=None) -> inst.Outcome:
    out, started = inst.Outcome(), False
    try:
        enabled = receipt.PUBLICATION_ENABLED if enabled is None else enabled
        run_dir = inst.RUN_DIR if run_dir is None else run_dir
        fields, digest = load_draft(draft, owner_uid, lstat)
        out.say(f"draft digest {digest}")
        fa._prepare_dir(run_dir)
        quarantine_fp = qa.expected_fingerprint(command, fa._write(run_dir, "quarantine.nft", q.render()))
        if quarantine_fp is None:
            raise ValueError("expected quarantine fingerprint unavailable")
        host, namespace = check_live(command, fields, ids, quarantine_fp, owner_uid=owner_uid, lstat=lstat, readlink=readlink)
        # Binding last: it is what makes the other two usable.
        targets = ((qa.FILTER_BASELINE, fields["filter_baseline"]), (qa.FILTER_OWNED, fields["filter_owned"]),
                   (qa.ENDPOINT_BINDING, fields["endpoint_binding"]))
        if any(os.path.lexists(path) for path, _ in targets):
            out.say("REFUSED: a receipt file already exists; nothing is overwritten. Review it by hand.")
            return out
        out.say("live state equals the draft")
        if not execute:
            out.status = "dry_run"
            out.say("DRY RUN: nothing was published.")
            return out
        if not enabled:
            out.say("REFUSED: publication is disabled in this revision (PUBLICATION_ENABLED is False); it needs the owner's separate approval")
            return out
        if confirm != digest[:12]:
            out.say("REFUSED: --confirm does not match the draft digest")
            return out
        for path, text in targets:
            started = True
            _create(path, text, owner_uid, lstat)
        check_live(command, fields, ids, quarantine_fp, owner_uid=owner_uid, lstat=lstat, readlink=readlink)
        out.status = "published"
        out.say("published: the filter records and endpoint binding. The quarantine is unchanged.")
        out.say(f"For the owner to review and record in the approved policy, not written here:\nhost={host}\nnamespace={namespace}")
        return out
    except Exception as exc:                                    # noqa: BLE001 - report, never remove anything
        if started:
            out.status = "publication_unverified"
            out.say(f"ERROR: {type(exc).__name__}; some receipt files may exist. Do NOT release; review them by hand.")
        else:
            out.say(f"REFUSED: {type(exc).__name__}; nothing was published")
        return out


def rebind_gateway(draft, new, gateway_id, *, observed=None, owner_uid=0, lstat=os.lstat) -> list[str]:
    """Exclusively write ``new``: ``draft`` with only the binding's Gateway id replaced and, given ``observed`` (``iptables -S``), the
    filter baseline. Never a file under /etc/olbos. Returns the changed rules."""
    import activation_draft as drafts
    fields, _ = load_draft(draft, owner_uid, lstat)
    binding = json.loads(fields["endpoint_binding"], object_pairs_hook=_unique)
    if not re.fullmatch(r"[0-9a-f]{64}", str(gateway_id)) or gateway_id in (binding["gateway_id"], *(p["id"] for p in binding["processes"])):
        raise ValueError("a new Gateway id is required")
    body = json.loads(gate._bounded_trusted_bytes(draft, owner_uid, lstat, limit=receipt.MAX_DRAFT, private=True))
    if body["fields"] != fields:
        raise ValueError("draft changed while reading")
    changes = []
    binding["gateway_id"] = gateway_id
    if observed is not None:
        text, added, removed = layout.rebaseline(fields["filter_baseline"], observed, fields["filter_owned"])
        changes = [f"added:   {line}" for line in added] + [f"removed: {line}" for line in removed]
        body["fields"]["filter_baseline"] = text
        binding["filter_layout"] = layout.verify_installed(text, observed, fields["filter_owned"])
    body["fields"]["endpoint_binding"] = receipt._canonical(binding) + "\n"
    drafts._exclusive(str(new), receipt._canonical(body) + "\n", official_file=qa.ENDPOINT_BINDING, owner_uid=owner_uid, lstat=lstat)
    return changes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--draft", type=Path, default=Path(inst.REVIEW_DIR) / receipt.DRAFT_NAME)
    for name in ("holder-id", "backend-id", "gateway-id"):
        ap.add_argument(f"--{name}", required=True)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--confirm", default="")
    ap.add_argument("--rebind-gateway", type=Path, metavar="NEW", help="only write a new review draft for a recreated Gateway")
    ap.add_argument("--accept-docker-changes", action="store_true", help="with --rebind-gateway: also refresh the filter baseline")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    ids = {"holder_id": args.holder_id, "backend_id": args.backend_id, "gateway_id": args.gateway_id}
    if len(set(ids.values())) != 3 or not all(re.fullmatch(r"[0-9a-f]{64}", v) for v in ids.values()):
        print("refused: three distinct full 64-hex ids are required.", file=sys.stderr)
        return 2
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("refused: another gateway gate, audit, start or apply run holds the lock.", file=sys.stderr)
        return 2
    try:
        if args.rebind_gateway:
            if args.execute:
                print("REFUSED: --rebind-gateway only writes a draft; nothing was written")
                return 1
            try:
                observed = inst.run(["iptables", "-S"]) if args.accept_docker_changes else None
                if observed is not None and observed.returncode != 0:
                    raise ValueError("filter rules unreadable")
                changes = rebind_gateway(str(args.draft), args.rebind_gateway, args.gateway_id,
                                         observed=observed.stdout if observed is not None else None)
            except Exception as exc:                            # noqa: BLE001 - labels only
                print(f"REFUSED: {type(exc).__name__}: {exc}; no usable draft was written")
                return 1
            if args.accept_docker_changes:
                print(f"filter rules changed since the installation: {len(changes)}")
                print("\n".join("  " + line for line in changes) if changes else "  none")
            print(f"review draft written to {args.rebind_gateway}; it approves nothing. Next: --draft {args.rebind_gateway}")
            return 0
        outcome = publish(draft=str(args.draft), ids=ids, execute=args.execute, confirm=args.confirm)
    finally:
        os.close(fd)
    print("\n".join(outcome.lines))
    return 0 if outcome.status in ("dry_run", "published") else 1


if __name__ == "__main__":
    sys.exit(main())
