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
   configuration digests and the command digest the gate just verified, the holder's process id and its kernel network-namespace
   identity, the exact fresh settings seed receipt, plus the expiry, and the expiry is in the future but at most one hour away. The file is read AGAIN, with a fresh clock,
   immediately before the action (after the second gate pass), so an expiry, revocation or replacement during the checks stops a start.
   Any drift in anything verified makes the old file useless;
4. the operator passes ``--execute`` and ``--confirm`` with the first twelve characters of the verified gateway id.

The action is exactly ``docker start <verified 64-hex gateway id>``. A zero or non-zero return of that command is NOT trusted: the
container's actual state is read back by id. Success is only ``started_verified``, judged AFTER the last verification pass: the container is running, its process is in the SAME
kernel network namespace as the verified holder's process (``/proc/<pid>/ns/net`` identity, not the HostConfig intent), and the holder
and both ids are unchanged. Every other outcome is a non-zero exit with its own status: ``refused`` (nothing started), ``start_failed``
(a definite refusal by the daemon, confirmed not running on two reads), ``exited_after_start`` (confirmed stopped, for example the locked command), ``contained`` (drift found, the
same container stopped and CONFIRMED not running) and ``containment_unverified`` (a stop failed or could not be confirmed, OR the start
command's outcome was ambiguous (timeout or exception): a daemon may still complete an in-flight start, so no observation clears it; treat
the container as possibly running and re-audit by hand before anything else is started). Stopping is the only containment: nothing here cancels orders, and protective stops live at
the broker, not in this container. Unexpected errors (a failing read or action) are contained the same way and never escape as a
crash after an action was attempted.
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

import gateway_startup_gate as gate
from gateway_seed_verify import verify as seed_verify

START_ENABLED = False          # reviewed change + owner activation approval (D4) required to flip; asserted by tests
ACTIVATION_FILE = "/etc/olbos/gateway-activation"
MAX_VALIDITY_SECONDS = 3600
SETTLE_SECONDS = 2.0
# What a start approval may be drafted for: the reviewed overlay's exact command, both flags, and the image's own user.
REVIEWED_OVERLAY = Path(__file__).resolve().parents[2] / "docker-compose.coolify.ibkr-start.yml"
REVIEWED_ENTRYPOINT = ["/bin/sh", "-ec"]
REVIEWED_FLAGS = ("OPS4_HANDOVER_APPROVED", "OPS4_START_UNLOCKED")
IMAGE_USERS = ("1000", "1000:1000")
_FULL = re.compile(r"[0-9a-f]{64}")
_HEX = re.compile(r"[0-9a-f]{64}")
PINNED_KEYS = ("gateway_id", "holder_id", "holder_pid", "holder_netns", "installed_host", "installed_namespace", "gateway_cfg", "holder_cfg",
               "command", "management")
DIGEST_KEYS = ("gateway_id", "holder_id", "holder_pid", "holder_netns", "installed_host", "installed_namespace", "gateway_cfg", "holder_cfg",
               "command", "management", "seed")


def activation_digest(pinned: dict, expires: int) -> str:
    """What the owner's activation file must bind: every identity and digest the gate verified, and the expiry."""
    parts = [str(pinned[k]) for k in DIGEST_KEYS]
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


STATUSES = ("refused", "started_verified", "start_failed", "exited_after_start", "contained", "containment_unverified")


class Outcome:
    def __init__(self):
        self.lines, self.status = [], "refused"

    @property
    def started(self):
        """True only for a start that was verified to be running in the holder's namespace."""
        return self.status == "started_verified"

    def say(self, text):
        self.lines.append(text)


def _problems(res):
    """Labels of failed gate checks other than the gate's own unconditional last one."""
    return sorted(k for k, ok in res.results.items() if not ok and k != gate.START_LABEL)


def _netns(readlink, pid):
    """Kernel network-namespace identity of a process (``net:[inode]``), or None when it cannot be read."""
    if not (isinstance(pid, str) and re.fullmatch(r"[1-9][0-9]{1,6}", pid)):
        return None
    try:
        value = readlink(f"/proc/{pid}/ns/net")
    except (OSError, ValueError):
        return None
    return value if isinstance(value, str) and re.fullmatch(r"net:\[[0-9]+\]", value) else None


def _verified(read, gate_kw, owner_uid, lstat, readlink):
    """One full verification pass: the gate (twice inside gate_stable) plus the holder's kernel namespace identity. Returns
    (labels of failed checks, pinned dict)."""
    res = gate.gate_stable(read, owner_uid=owner_uid, lstat=lstat, **gate_kw)
    pinned = dict(res.pinned)
    pinned["holder_netns"] = _netns(readlink, str(pinned.get("holder_pid") or ""))
    bad = _problems(res)
    if not all(isinstance(pinned.get(k), str) and pinned[k] for k in PINNED_KEYS) or not _FULL.fullmatch(str(pinned.get("gateway_id"))):
        bad = bad + ["verified identities incomplete"]
    if not bad:
        pinned["seed"] = seed_verify(read, pinned["gateway_id"])
        if pinned["seed"] is None:
            bad.append("fresh settings seed on selected Gateway volume is unverified")
    return bad, pinned


def _inspect(read, fmt, cid):
    r = read(gate.DOCKER + ["inspect", "-f", fmt, cid])
    return r.stdout.strip() if r is not None and r.returncode == 0 else None


def _state(read, cid):
    """(status, pid) of the verified container, each None when unreadable."""
    return _inspect(read, "{{.State.Status}}", cid), _inspect(read, "{{.State.Pid}}", cid)


def _stop_confirmed(read, act, cid):
    """Stop the verified container and CONFIRM it is not running. The stop's return value alone proves nothing."""
    try:
        act(gate.DOCKER + ["stop", cid])
    except Exception:                                           # noqa: BLE001 - a failed stop is judged by the state read below
        pass
    try:
        status, _ = _state(read, cid)
    except Exception:                                           # noqa: BLE001
        return False
    return status in ("exited", "created", "dead")


def start(read=gate.run, act=_act, *, execute=False, confirm="", clock=time.time, owner_uid=0, lstat=os.lstat,
          activation_file=ACTIVATION_FILE, enabled=None, readlink=os.readlink, sleep=time.sleep, activation_draft=None,
          minutes=30, **gate_kw) -> Outcome:
    """Verify, and (only when every condition holds) start the one verified gateway container. A failing read or action is contained,
    never an escaping exception after an action was attempted."""
    out = Outcome()
    attempted, cid, ambiguous = False, None, False
    try:
        enabled = START_ENABLED if enabled is None else enabled
        bad, pinned = _verified(read, gate_kw, owner_uid, lstat, readlink)
        if bad:
            out.say(f"REFUSED: {len(bad)} gate check(s) failed")
            out.lines.extend(f"  [FAIL] {label}" for label in bad)
            return out
        cid = pinned["gateway_id"]
        out.say("gate checks passed (all but the gate's own unconditional last check), twice, with identical identities and digests")
        if activation_draft is not None:
            if execute:
                out.say("REFUSED: --draft-activation is a dry-run option; nothing was started")
                return out
            import activation_draft as drafts                   # here: that module imports this one
            expires = drafts.write(activation_draft, lambda e: activation_digest(pinned, e), minutes,
                                   official_file=activation_file, owner_uid=owner_uid, lstat=lstat, clock=clock)
            out.status = "drafted"
            out.say(f"activation DRAFT written to {activation_draft}, expires at epoch {expires}; it approves nothing yet")
            out.say(f"after reading it, install it yourself: ln -T {activation_draft} {activation_file}")
            return out

        def authorised(state, label):
            digest, expires = _activation(activation_file, owner_uid, lstat)
            now = clock()
            if digest is None:
                out.say(f"REFUSED ({label}): no valid owner activation file (root-owned, 0400/0600, two exact lines)")
            elif not now < expires <= now + MAX_VALIDITY_SECONDS:
                out.say(f"REFUSED ({label}): the activation has expired, or is valid for more than one hour")
            elif digest != activation_digest(state, expires):
                out.say(f"REFUSED ({label}): the activation does not bind what the gate just verified (drift, or written for another state)")
            else:
                return True
            return False

        if not authorised(pinned, "first check"):
            return out
        out.say("owner activation matches the verified state")
        if not execute:
            out.say("DRY RUN: nothing was started. Use --execute with --confirm <first 12 characters of the gateway id> to start.")
            return out
        if not enabled:
            out.say("REFUSED: starting is disabled in this revision (START_ENABLED is False); it needs the owner's separate activation approval")
            return out
        if confirm != cid[:12]:
            out.say("REFUSED: --confirm does not match the verified gateway id")
            return out
        bad2, pinned2 = _verified(read, gate_kw, owner_uid, lstat, readlink)
        if bad2 or pinned2 != pinned:
            out.say("REFUSED: the verified state changed between the first check and the moment of starting")
            return out
        # The second pass can take long: re-read the activation file and the clock IMMEDIATELY before acting.
        if not authorised(pinned2, "immediately before the start"):
            return out
        attempted = True
        ok = False
        try:
            result = act(gate.DOCKER + ["start", cid])
            rc = None if result is None else result.returncode
            ok = rc == 0
            ambiguous = rc in (None, 124)                          # our wrapper's timeout code, or no result at all
        except Exception:                                          # noqa: BLE001 - an exception from the action is an ambiguous outcome
            ambiguous = True
        # The start command's return is not proof either way (a timeout can still leave the container running, and a daemon can
        # complete an in-flight start later): read the state back.
        if ambiguous:                                              # decided BEFORE any state read, which can itself fail
            return _contain(out, read, act, cid, "the start command's outcome is ambiguous (timeout or exception): a daemon may still "
                            "complete it", unverified=True)
        status, gpid = _state(read, cid)
        if status != "running":
            if not ok and status == "created":
                sleep(SETTLE_SECONDS)
                again, _ = _state(read, cid)
                if again == "created":
                    out.status = "start_failed"
                    out.say("START FAILED: the daemon refused the start and the container is confirmed not running (two reads)")
                    return out
                return _contain(out, read, act, cid, "the container's state changed after a failed start")
            if status in ("exited", "dead"):
                out.status = "exited_after_start"
                out.say(f"the container started and is no longer running (state: {status}); nothing is running")
                return out
            return _contain(out, read, act, cid, "the container's state after the start could not be confirmed")
        if not ok:
            return _contain(out, read, act, cid, "docker reported a failed start but the container is running")
        # Final judgement is made AFTER the last (possibly slow) verification pass, on freshly read state.
        after_bad, after = _verified_after(read, gate_kw, owner_uid, lstat, readlink)
        drift = [k for k in PINNED_KEYS if after.get(k) != pinned[k]]
        if after_bad or drift:
            return _contain(out, read, act, cid, "the verified state changed after the start")
        final_status, final_pid = _state(read, cid)
        if final_status in ("exited", "dead"):
            out.status = "exited_after_start"
            out.say(f"the container stopped during verification (state: {final_status}); nothing is running")
            return out
        if final_status != "running":
            return _contain(out, read, act, cid, "the container's final state could not be confirmed")
        if final_pid != gpid:
            return _contain(out, read, act, cid, "the container's process id changed during verification")
        gateway_ns = _netns(readlink, final_pid or "")
        if gateway_ns is None or gateway_ns != pinned["holder_netns"] or _netns(readlink, pinned["holder_pid"]) != pinned["holder_netns"]:
            return _contain(out, read, act, cid, "the running container is not in the holder's kernel network namespace")
        out.status = "started_verified"
        out.say("started the verified gateway container: running, in the holder's kernel network namespace, identities unchanged")
        return out
    except Exception as exc:                                    # noqa: BLE001 - never escape after an action was attempted
        out.say(f"ERROR: {type(exc).__name__}")
        if attempted and cid:
            return _contain(out, read, act, cid, "an unexpected error after the start was attempted", unverified=ambiguous)
        return out


EXPECTED_AFTER_START = frozenset({"gateway container is 'created' (never started)", gate.START_LABEL})
EXPECTED_AFTER_START = EXPECTED_AFTER_START | {"first pass failed: " + x for x in EXPECTED_AFTER_START}


def _verified_after(read, gate_kw, owner_uid, lstat, readlink):
    """Re-verification after the start. The gateway is no longer `created`, which (with the gate's own last check) is the ONLY
    expected gate difference; the pre-start seed receipt is intentionally not re-read after vendor startup. Every other failure, including a transient one the gate preserved as a `first pass failed` label, is drift."""
    res = gate.gate_stable(read, owner_uid=owner_uid, lstat=lstat, gateway_running=True, **gate_kw)
    bad = [k for k, ok in res.results.items() if not ok and k not in EXPECTED_AFTER_START]
    pinned = dict(res.pinned)
    pinned["holder_netns"] = _netns(readlink, str(pinned.get("holder_pid") or ""))
    return bad, pinned


def _contain(out, read, act, cid, why, unverified=False):
    confirmed = _stop_confirmed(read, act, cid)
    if confirmed and not unverified:
        out.status = "contained"
        out.say(f"CONTAINED: {why}; the same container was stopped and is confirmed not running")
    else:
        out.status = "containment_unverified"
        extra = " A stop was attempted and the container reads as not running, but that does not clear an in-flight start." if confirmed else ""
        out.say(f"CONTAINMENT UNVERIFIED: {why}.{extra} Treat the gateway container as possibly RUNNING, check it by hand (docker ps), and "
                "re-audit before anything else is started. Nothing here cancels orders; protective stops are at the broker.")
    return out


def reviewed_command() -> list[str]:
    """The overlay's command as the container receives it: the YAML block, with Compose's ``$$`` as ``$``."""
    _, marker, block = REVIEWED_OVERLAY.read_text().partition("    command:\n      - |\n")
    lines = block.splitlines()
    if not marker or not lines or not all(line.startswith(" " * 8) for line in lines):
        raise ValueError("reviewed command unreadable")
    return ["".join(line[8:] + "\n" for line in lines).replace("$$", "$")]


def _unreviewed(read, cid, pinned) -> list[str]:
    """Why this container is not the reviewed one. Values are never echoed: its environment holds the account name."""
    config = json.loads(_inspect(read, "{{json .Config}}", cid) or "null")
    env = config.get("Env") if isinstance(config, dict) else None
    if not isinstance(env, list) or not all(isinstance(e, str) for e in env):
        return ["the container configuration is unreadable"]
    why = []
    if pinned["command"] != gate.command_digest(REVIEWED_ENTRYPOINT, reviewed_command()):
        why.append("the entrypoint and command are not the reviewed ones")
    why.extend(f"{name} must be set exactly once, to yes" for name in REVIEWED_FLAGS
               if [e for e in env if e.split("=", 1)[0] == name] != [f"{name}=yes"])
    if config.get("User") not in IMAGE_USERS:
        why.append("the configured user is not the image's (1000)")
    return why


def draft_start_approval(path, read=gate.run, *, owner_uid=0, lstat=os.lstat, readlink=os.readlink, approval_file=gate.START_APPROVAL,
                         **gate_kw) -> Outcome:
    """Write a DRAFT of the start approval. Only when that approval is the single thing the gate still misses."""
    out = Outcome()
    try:
        bad, pinned = _verified(read, dict(gate_kw, start_approval=approval_file), owner_uid, lstat, readlink)
        if bad != [gate.APPROVAL_LABEL] or not pinned.get("start_approval"):
            out.say("REFUSED: the start approval must be the only failing check; nothing was written")
            out.lines.extend(f"  [FAIL] {label}" for label in bad)
            return out
        why = _unreviewed(read, pinned["gateway_id"], pinned)
        if why:
            out.say("REFUSED: this is not the reviewed Gateway; nothing was written")
            out.lines.extend(f"  [FAIL] {reason}" for reason in why)
            return out
        import activation_draft as drafts                       # here: that module imports this one
        drafts.write_value(path, pinned["start_approval"], official_file=approval_file, owner_uid=owner_uid, lstat=lstat)
        out.status = "drafted"
        out.say("reviewed command, both start flags and image user 1000 confirmed; the approval binds:")
        for label, key in (("command", "command"), ("host policy", "installed_host"), ("namespace policy", "installed_namespace"),
                           ("gateway configuration", "gateway_cfg"), ("holder configuration", "holder_cfg")):
            out.say(f"  {label}: {pinned[key]}")
        out.say(f"  image: {gate.compose_pin(gate_kw.get('compose', gate.COMPOSE))}")
        out.say(f"start approval DRAFT written to {path}; it approves nothing yet")
        out.say(f"after checking the image, command and policies it binds, install it yourself: ln -T {path} {approval_file}")
    except Exception as exc:                                    # noqa: BLE001 - nothing here changes a container
        out.say(f"REFUSED: {type(exc).__name__}; nothing was written")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--execute", action="store_true", help="actually start (still needs START_ENABLED, the activation file and --confirm)")
    ap.add_argument("--confirm", default="", help="first twelve characters of the verified gateway id")
    ap.add_argument("--draft-start-approval", metavar="PATH", help="write a draft of the start approval to this new file")
    ap.add_argument("--draft-activation", metavar="PATH", help="dry run: write a draft activation to this new file")
    ap.add_argument("--minutes", type=int, default=30, help="validity of the drafted activation (1 to 60)")
    args = ap.parse_args(argv)
    if args.draft_start_approval and (args.execute or args.draft_activation):
        ap.error("--draft-start-approval stands alone")
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("refused: another gateway gate, audit or start run holds the lock.", file=sys.stderr)
        return 2
    try:
        if args.draft_start_approval:
            outcome = draft_start_approval(args.draft_start_approval, **gate.management_kwargs())
        else:
            outcome = start(execute=args.execute, confirm=args.confirm, activation_draft=args.draft_activation, minutes=args.minutes,
                            **gate.management_kwargs())
    finally:
        os.close(fd)
    print("\n".join(outcome.lines))
    return 0 if outcome.status in ("started_verified", "drafted") else 1


if __name__ == "__main__":
    sys.exit(main())
