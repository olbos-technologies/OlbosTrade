"""Draft the owner's G4 exception approval file from the reviewed inventory proposal (the owner reviews and installs it; this tool never does).

The owner approved, on 2026-12-20, EXACTLY these four containers by exact identity and one cron file by exact content:
``coolify-proxy``, ``coolify``, ``coolify-sentinel`` (trusted infrastructure) and ``mcfinancial-app-1`` (the reviewed read-only application bind), plus
``/etc/cron.d/staticroute`` subject to revalidation of its SHA-256. This tool turns the inventory proposal written by ``management_inventory.py --write``
into the approval document ``management_exception.load_snapshot`` reads:

* the proposal must be a genuine proposal (``proposal_only``, its digest equal to its rows) whose peer names are EXACTLY the four approved names; a fifth,
  a missing one or a duplicate refuses;
* each row gets the role ``management_exception.role_for`` assigns to its name, nothing else is accepted;
* the cron file is read as the audit reads it (regular file, not a link, root-owned, not group/other-writable, under 64 KiB); its SHA-256 is computed
  from the live bytes and must equal the hash the owner reported (``--expect-cron-sha256``), and it must not mention the gateway or ibkr;
* the expiry is ``--days`` from now (default 7, at most 14);
* the draft is written exclusively (never overwritten), mode 0600, in a root-owned directory closed to group and others, and never at the approval path
  itself; it is then re-loaded through the very function the audit uses and must parse to exactly the four peers and the one cron file.

Installing the draft as ``/etc/olbos/management-exception.json`` (root-owned, 0400/0600) is the owner's own act, after reading it. The exception stays disabled
in code until a separate reviewed change enables it; neither this tool nor the file starts, stops or changes anything.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import gateway_startup_gate as gate
import management_exception as me
import management_inventory as mi

APPROVED_NAMES = ("coolify", "coolify-proxy", "coolify-sentinel", "mcfinancial-app-1")
APPROVED_CRON = "/etc/cron.d/staticroute"
MAX_DAYS = 14


def _proposal_rows(path: str, owner_uid: int, lstat):
    data = gate._bounded_trusted_bytes(path, owner_uid, lstat, private=True)
    if data is None:
        return None, "the proposal is not a stable, private, root-owned regular file"
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "the proposal is not valid JSON"
    if not (isinstance(doc, dict) and set(doc) == mi.PROPOSAL_KEYS and doc["proposal_only"] is True and isinstance(doc["peers"], list)):
        return None, "this is not an inventory proposal"
    peers = doc["peers"]
    if not all(isinstance(p, dict) and set(p) == mi.PEER_KEYS and isinstance(p["name"], str) for p in peers):
        return None, "a proposal row has unexpected fields"
    if doc["digest"] != mi.digest(peers):
        return None, "the proposal digest does not match its rows"
    names = [p["name"] for p in peers]
    if sorted(names) != sorted(APPROVED_NAMES):
        return None, "the proposal's peers are not exactly the four approved containers"
    return peers, None


def build(proposal: str, cron_file: str, expect_cron_sha256: str, days: int = 7, *, owner_uid: int = 0, lstat=os.lstat, clock=time.time):
    """(document, error). The document is the approval JSON object, validated by the same row validators the audit uses."""
    if not (type(days) is int and 1 <= days <= MAX_DAYS):
        return None, "the expiry must be between 1 and 14 days"
    if cron_file != APPROVED_CRON:
        return None, "only the approved cron file may be listed"
    peers, error = _proposal_rows(proposal, owner_uid, lstat)
    if error:
        return None, error
    data = gate._bounded_trusted_bytes(cron_file, owner_uid, lstat)
    if data is None:
        return None, "the cron file is not a stable, trusted regular file"
    import hashlib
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--proposal", required=True)
    ap.add_argument("--cron-file", default=APPROVED_CRON)
    ap.add_argument("--expect-cron-sha256", required=True, help="the SHA-256 the owner reports for the cron file (recomputed here from the live file)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--out", required=True, help="a NEW path in a root-owned directory closed to others; never the approval path")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root (it reads root-owned files).", file=sys.stderr)
        return 2
    doc, error = build(args.proposal, args.cron_file, args.expect_cron_sha256, args.days)
    if error:
        print("refused: " + error)
        return 1
    error, loaded = write(args.out, doc)
    if error:
        print(error)
        return 1
    peers, cron = loaded if loaded else (None, None)
    if peers is None or sorted(r["name"] for r in peers.values()) != sorted(APPROVED_NAMES) or list(cron) != [APPROVED_CRON]:
        print("the draft was written but does not re-load as the audit reads it; do not install it")
        return 1
    print(f"draft written: {args.out}")
    for row in sorted(peers.values(), key=lambda r: r["name"]):
        print(f"  {row['name']}  id={row['id'][:12]}  config={row['config_sha256'][:12]}  role={row['role']}  risks={','.join(row['risks'])}")
    print(f"  cron {APPROVED_CRON}  sha256={cron[APPROVED_CRON][:16]}...")
    print(f"expires {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(doc['expires']))} ({args.days} days)")
    print("Read the file, then install it yourself as root:  install -o root -g root -m 0400 <draft> /etc/olbos/management-exception.json")
    print("This does not enable the exception, start anything or approve a start.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
