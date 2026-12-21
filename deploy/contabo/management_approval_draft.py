"""Draft the owner's G4 exception approval file from the reviewed inventory proposal (the owner reviews and installs it; this tool never does).

The owner approved, on 2026-12-20, EXACTLY these four containers by exact identity and one cron file by exact content:
``coolify-proxy``, ``coolify``, ``coolify-sentinel`` (trusted infrastructure) and ``mcfinancial-app-1`` (the reviewed read-only application bind), plus
``/etc/cron.d/staticroute`` subject to revalidation of its SHA-256. This tool turns the inventory proposal written by ``management_inventory.py --write``
into the approval document ``management_exception.load_snapshot`` reads:

* the proposal must be a genuine, recent proposal (``proposal_only``, duplicate JSON keys refused, every field validated by the audit's own row
  validators BEFORE its digest is computed) whose peer names are EXACTLY the four approved names; a fifth, a missing one or a duplicate refuses. Its own
  ``digest`` only shows the file is internally consistent; AUTHENTICITY comes from ``--expect-proposal-digest``, a digest the owner recorded independently
  (``--show`` prints it, and ``management_inventory.py`` prints it on its screen) and which must equal the proposal's;
* each row gets the role ``management_exception.role_for`` assigns to its name, nothing else is accepted;
* the cron file is read as the audit reads it (regular file, not a link, root-owned, not group/other-writable, under 64 KiB); its SHA-256 is computed
  from the live bytes and must equal the hash the owner reported (``--expect-cron-sha256``), and it must not mention the gateway or ibkr;
* the expiry is ``--days`` from now (default 7, at most 14);
* the draft is written exclusively (never overwritten), mode 0600, in a root-owned directory closed to group and others, and never at the approval path
  itself; it is then re-loaded through the very function the audit uses and the loaded peer rows (every field) and the cron path and hash must equal
  the drafted ones exactly, not just in name.

Installing the draft as ``/etc/olbos/management-exception.json`` (root-owned, 0400/0600) is the owner's own act, after reading it. The exception is enabled in code, but accepts only a valid, unexpired, exact-identity approval; neither this tool nor installing the file authorizes a Gateway start.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time

import gateway_startup_gate as gate
import management_exception as me
import management_inventory as mi

APPROVED_NAMES = ("coolify", "coolify-proxy", "coolify-sentinel", "mcfinancial-app-1")
APPROVED_CRON = "/etc/cron.d/staticroute"
_HEX = re.compile(r"[0-9a-f]{64}")
MAX_DAYS = 14


def _no_duplicate_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _proposal_rows(path: str, owner_uid: int, lstat, clock=time.time, max_age_hours: int = 72):
    data = gate._bounded_trusted_bytes(path, owner_uid, lstat, private=True)
    if data is None:
        return None, None, "the proposal is not a stable, private, root-owned regular file"
    try:
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (ValueError, UnicodeDecodeError):
        return None, None, "the proposal is not valid JSON (or repeats a key)"
    if not (isinstance(doc, dict) and set(doc) == mi.PROPOSAL_KEYS and doc["proposal_only"] is True and isinstance(doc["peers"], list)):
        return None, None, "this is not an inventory proposal"
    peers = doc["peers"]
    if not all(isinstance(p, dict) and set(p) == mi.PEER_KEYS and isinstance(p["name"], str) and me.role_for(p["name"]) is not None for p in peers):
        return None, None, "a proposal row has unexpected fields or a name that has no permitted role"
    if me._rows([{**p, "role": me.role_for(p["name"])} for p in peers]) is None:        # types, hex ids, risks, duplicates: before any digest
        return None, None, "a proposal row does not pass the audit's own row validators"
    names = [p["name"] for p in peers]
    if sorted(names) != sorted(APPROVED_NAMES):
        return None, None, "the proposal's peers are not exactly the four approved containers"
    generated, now = doc["generated"], clock()
    if not (type(generated) is int and now - max_age_hours * 3600 <= generated <= now + 300):
        return None, None, f"the proposal is not recent (generated within the last {max_age_hours} hours); run the inventory again"
    if not (isinstance(doc["digest"], str) and doc["digest"] == mi.digest(peers)):
        return None, None, "the proposal digest does not match its rows"
    return peers, doc["digest"], None


def build(proposal: str, cron_file: str, expect_cron_sha256: str, expect_proposal_digest: str, days: int = 7, *, owner_uid: int = 0, lstat=os.lstat,
          clock=time.time, max_age_hours: int = 72):
    """(document, error). The document is the approval JSON object, validated by the same row validators the audit uses."""
    if not (type(days) is int and 1 <= days <= MAX_DAYS):
        return None, "the expiry must be between 1 and 14 days"
    if cron_file != APPROVED_CRON:
        return None, "only the approved cron file may be listed"
    if not (isinstance(expect_proposal_digest, str) and _HEX.fullmatch(expect_proposal_digest)):
        return None, "--expect-proposal-digest must be the 64-hex digest the owner recorded independently"
    peers, digest, error = _proposal_rows(proposal, owner_uid, lstat, clock, max_age_hours)
    if error:
        return None, error
    if digest != expect_proposal_digest:
        return None, "the proposal is not the one the owner reviewed (its digest differs from the recorded one); do not approve it"
    data = gate._bounded_trusted_bytes(cron_file, owner_uid, lstat)
    if data is None:
        return None, "the cron file is not a stable, trusted regular file"
    live = hashlib.sha256(data).hexdigest()
    if live != expect_cron_sha256:
        return None, "the cron file's SHA-256 is not the one the owner reported; it changed or the hash is wrong; do not approve it unseen"
    if not me.cron_accepts(cron_file, data, {cron_file: live}):
        return None, "the cron file cannot be accepted (it mentions the gateway or ibkr, or is not text)"
    rows = [{**p, "role": me.role_for(p["name"])} for p in sorted(peers, key=lambda r: r["name"])]
    doc = {"decision": me.DECISION, "expires": int(clock()) + days * 86400, "peers": rows, "cron_files": [{"path": cron_file, "sha256": live}]}
    if me._rows(doc["peers"]) is None or me._cron_rows(doc["cron_files"]) != {cron_file: live}:
        return None, "the drafted rows do not pass the audit's own validators"
    return doc, None


def same(doc: dict, loaded) -> bool:
    """The re-loaded approval holds EXACTLY the drafted peer rows (every field, keyed by full id) and exactly the drafted cron path and hash."""
    if not (isinstance(loaded, tuple) and len(loaded) == 2 and isinstance(loaded[0], dict) and isinstance(loaded[1], dict)):
        return False
    want = {r["id"]: {**r, "risks": sorted(r["risks"])} for r in doc["peers"]}
    return loaded[0] == want and loaded[1] == {c["path"]: c["sha256"] for c in doc["cron_files"]}


def write(path: str, doc: dict, owner_uid: int = 0, lstat=os.lstat, clock=time.time):
    """Create the draft exclusively and re-load it as the audit would. Returns (error, loaded)."""
    real = os.path.realpath(path)
    if real == os.path.realpath(me.APPROVAL_FILE) or os.path.basename(real) == os.path.basename(me.APPROVAL_FILE):
        return "refused: this tool never writes the approval file; the owner installs it after reading", None
    if not gate._trusted_dir(os.path.dirname(real) or "/", owner_uid, lstat):
        return "refused: the destination directory must be a real directory owned by root and closed to group and others", None
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        return "refused: the destination exists, is a link, or cannot be created", None
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.write("\n")
    loaded = me.load_snapshot(path, owner_uid, lstat, clock)
    return None, loaded


def show(proposal: str, owner_uid: int = 0, lstat=os.lstat, clock=time.time, max_age_hours: int = 72) -> list[str]:
    """What the owner records BEFORE drafting: the proposal's rows (names, short ids) and its digest. Reads only; writes nothing."""
    peers, digest, error = _proposal_rows(proposal, owner_uid, lstat, clock, max_age_hours)
    if error:
        return ["refused: " + error]
    lines = [f"  {p['name']}  id={p['id'][:12]}  config={p['config_sha256'][:12]}  risks={','.join(p['risks'])}" for p in sorted(peers, key=lambda r: r["name"])]
    return lines + [f"proposal digest={digest}", "Record this digest independently (compare the rows with the inventory you reviewed), then pass it as --expect-proposal-digest."]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--proposal", required=True)
    ap.add_argument("--show", action="store_true", help="print the proposal's rows and digest and exit; writes nothing")
    ap.add_argument("--cron-file", default=APPROVED_CRON)
    ap.add_argument("--expect-cron-sha256", help="the SHA-256 the owner reports for the cron file (recomputed here from the live file)")
    ap.add_argument("--expect-proposal-digest", help="the proposal digest the owner recorded independently")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--max-age-hours", type=int, default=72)
    ap.add_argument("--out", help="a NEW path in a root-owned directory closed to others; never the approval path")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root (it reads root-owned files).", file=sys.stderr)
        return 2
    if args.show:
        lines = show(args.proposal, max_age_hours=args.max_age_hours)
        print("\n".join(lines))
        return 1 if lines[0].startswith("refused") else 0
    if not (args.out and args.expect_cron_sha256 and args.expect_proposal_digest):
        print("refused: --out, --expect-cron-sha256 and --expect-proposal-digest are all required")
        return 1
    doc, error = build(args.proposal, args.cron_file, args.expect_cron_sha256, args.expect_proposal_digest, args.days, max_age_hours=args.max_age_hours)
    if error:
        print("refused: " + error)
        return 1
    error, loaded = write(args.out, doc)
    if error:
        print(error)
        return 1
    if not same(doc, loaded):
        print("the draft was written but does not re-load exactly as drafted; do not install it")
        return 1
    peers, cron = loaded
    print(f"draft written: {args.out}")
    for row in sorted(peers.values(), key=lambda r: r["name"]):
        print(f"  {row['name']}  id={row['id'][:12]}  config={row['config_sha256'][:12]}  role={row['role']}  risks={','.join(row['risks'])}")
    print(f"  cron {APPROVED_CRON}  sha256={cron[APPROVED_CRON][:16]}...")
    print(f"expires {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(doc['expires']))} ({args.days} days)")
    print("Read the file, then install it with the no-clobber command in G4_HOST_EVIDENCE.md. This does not enable anything, start anything or approve a start.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
