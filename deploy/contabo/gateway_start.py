#!/usr/bin/env python3
"""G4 fail-closed manual start of the Contabo IBKR Gateway (D2): the ONLY code that may start the verified gateway container.

DISABLED IN THIS REVISION. ``START_ENABLED`` is False; flipping it is a reviewed change that needs the owner's separate activation
approval (D4). With it False this tool can verify and report (dry run) but can never start anything. It never edits Compose, unlocks
the gateway's startup lock, removes the manual-start marker, enters credentials or touches the broker; the gateway's command is
whatever the approved, digest-bound configuration says (today the unconditional lock, which exits at once and never reaches the vendor
entrypoint), so even an enabled start can only run what the owner approved.

A start happens only when ALL of these hold, checked in this order and again immediately before acting:

1. root, holding the gate's exclusive lock;
2. `gateway_startup_gate.gate_stable` (the bypass audit, host and namespace policy fingerprints, holder idle and healthy, the
   gateway `created` and never started, joined to exactly the holder's namespace, unprivileged, no ports, digest-pinned image,
   paper/read-only/secondary environment, the root-owned start approval binding every digest) passes EVERY check except its own
   unconditional last one, and twice in a row with identical verified ids and digests;
3. an owner activation file (`/etc/olbos/gateway-activation`, root-owned, mode 0400 or 0600, no symlink) holds
   ``activate=<sha256>`` and ``expires=<epoch>``: the digest binds the gateway id, holder id, both policy fingerprints, both
   configuration digests and the command digest the gate just verified, plus the expiry, and the expiry is in the future but at most
   one hour away. Any drift in anything verified makes the old file useless;
4. the operator passes ``--execute`` and ``--confirm`` with the first twelve characters of the verified gateway id.

The action is exactly ``docker start <verified 64-hex gateway id>``. Afterwards the namespace, identity and holder health are
re-checked; on any difference the gateway is stopped (``docker stop`` on the same id). Stopping is the only containment: nothing here
cancels orders, and protective stops live at the broker, not in this container.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
import time

import gateway_startup_gate as gate

START_ENABLED = False          # reviewed change + owner activation approval (D4) required to flip; asserted by tests
ACTIVATION_FILE = "/etc/olbos/gateway-activation"
MAX_VALIDITY_SECONDS = 3600
_FULL = re.compile(r"[0-9a-f]{64}")
_HEX = re.compile(r"[0-9a-f]{64}")
PINNED_KEYS = ("gateway_id", "holder_id", "holder_pid", "installed_host", "installed_namespace", "gateway_cfg", "holder_cfg", "command")


def activation_digest(pinned: dict, expires: int) -> str:
    """What the owner's activation file must bind: every identity and digest the gate verified, and the expiry."""
    parts = [str(pinned[k]) for k in ("gateway_id", "holder_id", "installed_host", "installed_namespace", "gateway_cfg", "holder_cfg", "command")]
    return hashlib.sha256(("activate|" + "|".join(parts) + f"|{expires}").encode()).hexdigest()


def _activation(path, owner_uid, lstat):
    """(digest, expires) from a trusted, owner-only file, else (None, None)."""
    try:
        st = lstat(path)
    except OSError:
        return None, None
    if (st.st_mode & 0o7777) not in (0o400, 0o600) or not gate._trusted_file(path, owner_uid, lstat):
        return None, None
    text = gate._read_text(path, owner_uid, lstat)
    if text is None:
        return None, None
    lines = text.splitlines()
    if len(lines) != 2 or not lines[0].startswith("activate=") or not lines[1].startswith("expires="):
        return None, None
    digest, expires = lines[0][9:], lines[1][8:]
    if not _HEX.fullmatch(digest) or not re.fullmatch(r"[1-9][0-9]{0,11}", expires):
        return None, None
    return digest, int(expires)


def _act(argv):
    """The only two mutating commands this module can run, each on a full 64-hex id."""
    if not (len(argv) == 5 and argv[:3] == gate.DOCKER and argv[3] in ("start", "stop") and _FULL.fullmatch(argv[4])):
        raise PermissionError("command outside the exact start/stop templates")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, env=gate.SAFE_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(argv, 124, "", "")


class Outcome:
    def __init__(self):
        self.lines, self.started = [], False

    def say(self, text):
        self.lines.append(text)


def _problems(res):
    """Labels of failed gate checks other than the gate's own unconditional last one."""
    return sorted(k for k, ok in res.results.items() if not ok and k != gate.START_LABEL)


def start(read=gate.run, act=_act, *, execute=False, confirm="", clock=time.time, owner_uid=0, lstat=os.lstat,
          activation_file=ACTIVATION_FILE, enabled=None, **gate_kw) -> Outcome:
    """Verify, and (only when every condition holds) start the one verified gateway container. Never raises on bad input."""
    out = Outcome()
    enabled = START_ENABLED if enabled is None else enabled
    first = gate.gate_stable(read, owner_uid=owner_uid, lstat=lstat, **gate_kw)
    bad = _problems(first)
    if bad:
        out.say(f"REFUSED: {len(bad)} gate check(s) failed")
        out.lines.extend(f"  [FAIL] {label}" for label in bad)
        return out
    pinned = dict(first.pinned)
    if not all(isinstance(pinned.get(k), str) and pinned[k] for k in PINNED_KEYS) or not _FULL.fullmatch(pinned["gateway_id"]):
        out.say("REFUSED: verified identities incomplete")
        return out
    out.say("gate checks passed (all but the gate's own unconditional last check), twice, with identical identities and digests")
    digest, expires = _activation(activation_file, owner_uid, lstat)
    now = clock()
    if digest is None:
        out.say("REFUSED: no valid owner activation file (root-owned, 0400/0600, two exact lines)")
        return out
    if not now < expires <= now + MAX_VALIDITY_SECONDS:
        out.say("REFUSED: the activation has expired, or is valid for more than one hour")
        return out
    if digest != activation_digest(pinned, expires):
        out.say("REFUSED: the activation does not bind what the gate just verified (something drifted, or it was written for another state)")
        return out
    out.say("owner activation matches the verified state")
    if not execute:
        out.say("DRY RUN: nothing was started. Use --execute with --confirm <first 12 characters of the gateway id> to start.")
        return out
    if not enabled:
        out.say("REFUSED: starting is disabled in this revision (START_ENABLED is False); it needs the owner's separate activation approval")
        return out
    if confirm != pinned["gateway_id"][:12]:
        out.say("REFUSED: --confirm does not match the verified gateway id")
        return out
    second = gate.gate_stable(read, owner_uid=owner_uid, lstat=lstat, **gate_kw)
    if _problems(second) or second.pinned != pinned:
        out.say("REFUSED: the verified state changed between the first check and the moment of starting")
        return out
    result = act(gate.DOCKER + ["start", pinned["gateway_id"]])
    if result is None or result.returncode != 0:
        out.say("START FAILED: docker did not start the verified container")
        return out
    out.started = True
    out.say("started the verified gateway container")
    after = gate.gate_stable(read, owner_uid=owner_uid, lstat=lstat, **gate_kw)
    # The gateway is no longer `created`; every other verified identity and digest must be unchanged.
    allowed_changes = {"{}".format("gateway container is 'created' (never started)"), gate.START_LABEL}
    drift = [k for k, ok in after.results.items() if not ok and k not in allowed_changes and not k.startswith("first pass failed")]
    moved = {k for k in pinned if after.pinned.get(k) != pinned[k]}
    if drift or moved:
        act(gate.DOCKER + ["stop", pinned["gateway_id"]])
        out.say("CONTAINED: the state changed after the start; the gateway container was stopped")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--execute", action="store_true", help="actually start (still needs START_ENABLED, the activation file and --confirm)")
    ap.add_argument("--confirm", default="", help="first twelve characters of the verified gateway id")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("refused: another gateway gate, audit or start run holds the lock.", file=sys.stderr)
        return 2
    try:
        outcome = start(execute=args.execute, confirm=args.confirm)
    finally:
        os.close(fd)
    print("\n".join(outcome.lines))
    return 0 if outcome.started else 1


if __name__ == "__main__":
    sys.exit(main())
