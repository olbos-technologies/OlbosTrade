"""Read-only inventory of the containers that can reach the host, for the owner's review of the G4 management exception.

The G4 audit refuses every container that mounts the Docker socket, a system path, or carries host-level privilege. On the shared Contabo
VPS that includes Coolify's management plane. The owner has decided to accept it as trusted infrastructure, but only by EXACT identity
(``management_exception``). This tool produces the evidence for that review; it decides nothing:

* it runs only the gate's allow-listed read-only ``docker ps`` / ``docker inspect`` commands, under the gate's lock, as root;
* it classifies every container with ``peer_risk.labels`` (the same classifier the audit uses) and builds each row with
  ``management_exception.identity``, so the rows are exactly what the audit will later compare against;
* it collects TWICE and refuses when the two reads differ (a container that is being redeployed has no stable identity to review);
* it flags every peer that must never be accepted as management: the gateway and its holder, anything that looks like the gateway, a
  peer with no risk label (the exception cannot represent it, so it keeps being refused), and a peer whose identity cannot be read;
* the screen shows names, short ids, risk labels and a digest, never environment values, labels or raw inspect output;
* ``--write PATH`` saves a PROPOSAL (``proposal_only: true``, no decision, no expiry, no role) that ``management_exception.load`` can never
  read as an approval. It refuses to write at or under the approval path, to overwrite anything, or into a directory that is not
  root-owned and closed to others. Turning a proposal into an approval is the owner's own act: add the decision sentence, a
  short expiry and the distinct permitted role to each row they have reviewed, then save it as ``/etc/olbos/management-exception.json`` (0400/0600).

It never starts, stops or changes a container and never enables the exception. A clean inventory is not an approval and does not say the
peers are trustworthy.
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
import peer_risk
import reviewed_app_bind

PROPOSAL_KEYS = {"proposal_only", "generated", "peers", "digest"}
PEER_KEYS = {"id", "name", "image_id", "config_sha256", "risks"}


def _classify(row, name: str) -> list[str]:
    """Reasons this peer can never be accepted as a management peer (empty when it may be proposed)."""
    why = []
    if name in (gate.GATEWAY_NAME, gate.HOLDER_NAME) or gate.GATEWAY_WORDS.search(name):
        why.append("looks_like_the_gateway_or_its_holder")
    if not row["risks"]:
        why.append("no_risk_label_the_exception_cannot_represent_it")
    if me._rows([{**row, "role": me.role_for(name)}]) is None:
        why.append("identity_not_representable")
    return why


def collect(runner=gate.run) -> dict | None:
    """{'peers': [...], 'ineligible': [...], 'unreadable': int} for every peer that can reach the host, or None when docker cannot be listed."""
    rows = gate._containers(runner)
    if rows is None:
        return None
    peers, ineligible, unreadable = [], [], 0
    own = gate.own_containers(runner, rows)
    for cid, name in rows:
        if cid in own:
            continue                                            # our own Gateway or backend, holding only its reviewed read-only bind
        mounts = gate._json(gate._inspect(runner, "{{json .Mounts}}", cid))
        host_config = gate._json(gate._inspect(runner, "{{json .HostConfig}}", cid))
        risks = peer_risk.labels(host_config, mounts) if isinstance(mounts, list) else None
        if risks is None:
            unreadable += 1
            continue
        _, reason = gate._check_mounts(runner, mounts, strict=False)
        if not (risks or reason or gate._escape_reason(host_config)):
            continue                                            # an ordinary peer: the audit does not need it reviewed
        ident, image_id = gate._inspect(runner, "{{.Id}}", cid), gate._inspect(runner, "{{.Image}}", cid)
        row = me.identity(ident.stdout.strip() if gate._ok(ident) else "", name,
                          image_id.stdout.strip().removeprefix("sha256:") if gate._ok(image_id) else "", host_config,
                          gate._json(gate._inspect(runner, "{{json .Config}}", cid)), mounts)
        if row is None:
            unreadable += 1
            continue
        why = _classify(row, name)
        if name == reviewed_app_bind.APP and not reviewed_app_bind.eligible(name, host_config, mounts):
            why.append("ordinary_app_bind_not_runtime_verified")
        (ineligible if why else peers).append({**row, "why": why} if why else row)
    key = lambda r: r["id"]                                     # noqa: E731
    return {"peers": sorted(peers, key=key), "ineligible": sorted(ineligible, key=key), "unreadable": unreadable}


def collect_stable(runner=gate.run) -> dict | None:
    """Two reads that must agree; None when docker cannot be listed or the host changed between them."""
    first = collect(runner)
    second = collect(runner) if first is not None else None
    return first if first is not None and first == second else None


def digest(peers: list) -> str:
    return hashlib.sha256(json.dumps(sorted(peers, key=lambda r: r["id"]), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def proposal(inv: dict, clock=time.time) -> dict:
    return {"proposal_only": True, "generated": int(clock()), "peers": inv["peers"], "digest": digest(inv["peers"])}


def screen(inv: dict | None) -> list[str]:
    """Fixed labels, names, 12-character ids, risk labels and a digest. No environment, labels, mounts or raw inspect output."""
    if inv is None:
        return ["INVENTORY REFUSED: docker could not be listed, or the containers changed between two reads. Nothing is proposed."]
    out = [f"{len(inv['peers'])} peer(s) can be reviewed in their distinct roles; {len(inv['ineligible'])} must stay refused; "
           f"{inv['unreadable']} unreadable."]
    for r in inv["peers"]:
        prefix = "APP BIND" if me.role_for(r["name"]) == reviewed_app_bind.ROLE else "REVIEW"
        out.append(f"  {prefix}  {r['name']}  id={r['id'][:12]}  risks={','.join(r['risks'])}  config={r['config_sha256'][:12]}")
    for r in inv["ineligible"]:
        out.append(f"  REFUSED {r['name']}  id={r['id'][:12]}  risks={','.join(r['risks']) or 'none'}  because={','.join(r['why'])}")
    if inv["unreadable"]:
        out.append("  UNREADABLE peers keep the audit refusing until they can be read.")
    if inv["peers"]:
        out.append(f"  proposal digest={digest(inv['peers'])}  (record it independently; the approval helper needs it as --expect-proposal-digest)")
    return out


def write_proposal(path: str, inv: dict, owner_uid: int = 0, lstat=os.lstat, clock=time.time) -> str | None:
    """Create the proposal file exclusively (0600). Returns a refusal reason, or None when written."""
    if inv is None or inv["ineligible"] or inv["unreadable"] or not inv["peers"]:
        return "refused: there is nothing proposable, or a peer that must stay refused or unreadable is present"
    real = os.path.realpath(path)
    if os.path.basename(real) == os.path.basename(me.APPROVAL_FILE) or real == os.path.realpath(me.APPROVAL_FILE):
        return "refused: this tool never writes the approval file; the owner writes it after reviewing"
    parent = os.path.dirname(real) or "/"
    if not gate._trusted_dir(parent, owner_uid, lstat):
        return "refused: the destination directory must be a real directory owned by root and closed to group and others"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        return "refused: the destination exists, is a link, or cannot be created"
    with os.fdopen(fd, "w") as f:
        json.dump(proposal(inv, clock), f, indent=1, sort_keys=True)
        f.write("\n")
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", metavar="PATH", help="save a proposal (never an approval) at a new path in a root-owned, closed directory")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root (it reads the Docker socket).", file=sys.stderr)
        return 2
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("refused: another gateway gate or audit run holds the lock (or it cannot be taken).", file=sys.stderr)
        return 2
    try:
        inv = collect_stable()
    finally:
        os.close(fd)
    print("\n".join(screen(inv)))
    code = 0 if inv is not None and not inv["ineligible"] and not inv["unreadable"] else 1
    if args.write:
        why = write_proposal(args.write, inv)
        print(why or "proposal written (not an approval): the owner reviews it, then writes the approval file by hand.")
        code = code or (1 if why else 0)
    print("Read-only; nothing was changed, started or approved.")
    return code


if __name__ == "__main__":
    sys.exit(main())

