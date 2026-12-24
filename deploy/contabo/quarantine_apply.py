#!/usr/bin/env python3
"""Quarantine lifecycle for the two dedicated IBKR bridges: status, install and release (shipped DISABLED).

The quarantine (``ibkr_pre_attach_quarantine``) is two nft tables of unconditional drops on ``olbosibkr0`` and ``olbosibkr1`` that no later
permit can override. This tool is the only code that installs or removes them, and it touches exactly those two tables and nothing else.

* ``status`` is read-only and always available: which tables exist, whether they equal the rendered ones, and how many members each network has.
* ``install`` only ever ADDS protection, so it is allowed with endpoints already attached, and before the networks or Docker exist (the tables name the
  bridges by string; the boot-time unit relies on that). The rules replace the two tables in one nft transaction
  (declare, delete, redefine) and must read back with exactly the fingerprint computed in a throwaway namespace. A rejected transaction changes
  nothing. A read-back that differs is re-applied once; if it still differs nothing is removed, even if the networks appeared empty.
  Membership can change between reads. The result is ``containment_unverified`` (treat the bridges as unprotected and attach nothing).
* ``release`` removes the two tables only after revalidating, IMMEDIATELY BEFORE: the host and namespace guard fingerprints equal the owner's
  approved ones, the iptables filter layout verifies against the recorded baseline and the owned chain, the two networks hold exactly the planned
  members, the Gateway is ``created`` and has never started, the backend's broker writes and execution are off with the manual-start marker
  present, and an owner activation file bound to that verified state is fresh (read again at the last moment). It deletes in one transaction and
  revalidates IMMEDIATELY AFTER: everything again, with the tables gone. Any failed or ambiguous read, any drift, or any error after the first
  change re-installs the quarantine, confirms it, and reports ``release_reverted`` (or ``containment_unverified``). It never starts a container.

ENABLED FOR THE CUTOVER (``LIFECYCLE_ENABLED``). Without ``--execute``, ``install`` and ``release`` only plan and report. Enabling them was a
reviewed change that needs the owner's separate approval. ``release`` cannot succeed until the filter baseline and the owned-chain record
exist (written by the operational integration of the compatibility layer), together with an approved endpoint-binding receipt. No receipt writer is provided; without one it refuses. Every check is point-in-time: root and the
trusted Coolify plane can change rules or attach a container between two reads, which the two passes narrow and do not close.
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

import activation_draft as activation_drafts
import firewall_apply as fa
import gateway_start as gs
import gateway_startup_gate as gate
import ibkr_bridge_layout as layout
import ibkr_egress
import ibkr_pre_attach_quarantine as q

LIFECYCLE_ENABLED = True  # switched on for the cutover; --execute still needs the owner's confirmation and activation
TABLES = (("inet", q.TABLE), ("bridge", q.TABLE))
RUN_DIR = "/run/olbos-quarantine"
FILE_NAMES = ("quarantine.nft", "release.nft")
ACTIVATION_FILE = "/etc/olbos/quarantine-release-activation"
FILTER_BASELINE = "/etc/olbos/filter-baseline.iptables"
FILTER_OWNED = "/etc/olbos/filter-owned.iptables"
ENDPOINT_BINDING = "/etc/olbos/quarantine-endpoint-binding.json"
NETWORKS = (ibkr_egress.BROKER, ibkr_egress.EGRESS)
STATUSES = ("refused", "check_failed", "dry_run", "installed_verified", "released_verified",
            "release_reverted", "containment_unverified")
EVIDENCE_PREFIX = "release evidence: "          # the record ``cutover_gate.py`` takes as ``firewall.release``
SCRATCH = ("import json,subprocess,sys\n"
           "subprocess.run(['nft','-f',sys.argv[1]],check=True,capture_output=True,text=True,timeout=30)\n"
           "docs=[json.loads(subprocess.run(['nft','-j','list','table',f,n],check=True,capture_output=True,text=True,timeout=30).stdout)"
           " for f,n in (('inet','olbos_ibkr_quarantine'),('bridge','olbos_ibkr_quarantine'))]\n"
           "print(json.dumps(docs))\n")
_FULL = re.compile(r"[0-9a-f]{64}")
_PID = re.compile(r"[1-9][0-9]{1,6}")


def _file_ok(path) -> bool:
    return isinstance(path, str) and os.path.dirname(path) == RUN_DIR and os.path.basename(path) in FILE_NAMES


def _nft_allowed(rest: list) -> bool:
    if (len(rest) == 3 and rest[:2] == ["-c", "-f"]) or (len(rest) == 2 and rest[0] == "-f"):
        return _file_ok(rest[-1])
    if len(rest) == 4 and rest[:2] == ["list", "table"]:
        return (rest[2], rest[3]) in TABLES
    return len(rest) == 5 and rest[:3] == ["-j", "list", "table"] and ((rest[3], rest[4]) in TABLES or (rest[3], rest[4]) in fa.ALL_TABLES)


def allowed(argv: list) -> bool:
    """Exact templates; the only writes are ``nft -f`` of a fixed file in the private directory."""
    if not argv or not all(isinstance(a, str) for a in argv):
        return False
    if argv == ["ip", "-j", "-d", "link", "show"]:
        return True
    if argv[0] == "nsenter":
        if len(argv) == 8 and argv[1] == "-t" and _PID.fullmatch(argv[2]) and argv[3:] == ["-n", "ip", "-j", "addr", "show"]:
            return True
        return (len(argv) == 10 and argv[1] == "-t" and _PID.fullmatch(argv[2]) is not None and argv[3] == "-n" and argv[4] == "nft"
                and argv[5:8] == ["-j", "list", "table"] and (argv[8], argv[9]) in fa.NS_TABLES)
    if argv[0] == "nft":
        return _nft_allowed(argv[1:])
    if argv == ["iptables", "-S"]:
        return True
    if argv[0] == "unshare":
        return len(argv) == 7 and argv[1:6] == ["--net", "python3", "-I", "-c", SCRATCH] and _file_ok(argv[6])
    if argv[:3] == gate.DOCKER:
        rest = argv[3:]
        return ((len(rest) == 3 and rest[:2] == ["network", "inspect"] and (rest[2] in NETWORKS or _FULL.fullmatch(rest[2]) is not None))
                or (len(rest) == 4 and rest[:3] == ["inspect", "--type", "container"] and _FULL.fullmatch(rest[3]) is not None))
    return False


def run(argv: list):
    if not allowed(argv):
        raise PermissionError("command outside the exact templates")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, env=gate.SAFE_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(argv, 124, "", "")


def _ok(r) -> bool:
    return r is not None and r.returncode == 0


def _json(r):
    try:
        return json.loads(r.stdout) if _ok(r) else None
    except ValueError:
        return None


class Outcome:
    def __init__(self):
        self.lines, self.status = [], "refused"

    def say(self, text):
        self.lines.append(text)


# ── state reads ──────────────────────────────────────────────────────────────

def snapshots(read):
    """Current text of each quarantine table, or None when it does not exist. An unreadable table raises."""
    snap = {}
    for fam, name in TABLES:
        r = read(["nft", "list", "table", fam, name])
        if _ok(r):
            snap[(fam, name)] = r.stdout
        elif r is not None and r.returncode == 1 and "No such file" in (r.stderr or ""):
            snap[(fam, name)] = None
        else:
            raise RuntimeError("table state unreadable")
    return snap


def installed_fingerprint(read):
    docs = [_json(read(["nft", "-j", "list", "table", fam, name])) for fam, name in TABLES]
    return gate._fingerprint_of(docs) if all(docs) else None


def expected_fingerprint(read, file):
    docs = _json(read(["unshare", "--net", "python3", "-I", "-c", SCRATCH, file]))
    return gate._fingerprint_of(docs) if isinstance(docs, list) and len(docs) == len(TABLES) else None


def member_counts(read):
    """{network name: set of member container ids}, or None when a network cannot be read."""
    out = {}
    for name in NETWORKS:
        data = _json(read(gate.DOCKER + ["network", "inspect", name]))
        if not (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict)):
            return None
        if "Containers" not in data[0]:
            return None
        members = data[0]["Containers"]
        if members is not None and not isinstance(members, dict):
            return None
        out[name] = set(members or {})
    return out


def state(read, want_fp):
    """'present' (both tables, exactly the rendered ones), 'absent' (neither), or 'other' (anything else, including unreadable)."""
    try:
        snap = snapshots(read)
    except RuntimeError:
        return "other"
    if all(v is None for v in snap.values()):
        return "absent"
    if all(v is not None for v in snap.values()) and want_fp is not None and installed_fingerprint(read) == want_fp:
        return "present"
    return "other"


def _prepare_dir(directory):
    fa._prepare_dir(directory)


def _write(directory, name, text):
    return fa._write(directory, name, text)


def _reinstall(read, run_dir, text, want_fp):
    """Put the quarantine back (one transaction) and confirm it by fingerprint."""
    try:
        path = os.path.join(run_dir, "quarantine.nft")
        if not os.path.exists(path):
            path = _write(run_dir, "quarantine.nft", text)
        r = read(["nft", "-f", path])
        return _ok(r) and state(read, want_fp) == "present"
    except Exception:                                           # noqa: BLE001
        return False


# ── status ───────────────────────────────────────────────────────────────────

def status(read=run, run_dir=RUN_DIR) -> list[str]:
    """Read-only network report; creates private scratch files and a temporary namespace."""
    lines = []
    try:
        _prepare_dir(run_dir)
        want = expected_fingerprint(read, _write(run_dir, "quarantine.nft", q.render()))
    except Exception:                                           # noqa: BLE001
        want = None
    st = state(read, want)
    lines.append(f"quarantine: {st}" + ("" if want else " (the expected fingerprint could not be computed)"))
    members = member_counts(read)
    if members is None:
        lines.append("networks: unreadable")
    else:
        for name in NETWORKS:
            lines.append(f"network {name}: {len(members[name])} member(s)")
    lines.append("read-only; no live network rules were changed")
    lines.append("RESULT: verified_present" if st == "present" and members is not None else "RESULT: containment_unverified")
    return lines


# ── install ──────────────────────────────────────────────────────────────────

def _digest(text, want_fp):
    return hashlib.sha256(f"{text}|{want_fp}".encode()).hexdigest()


def install(read=run, *, execute=False, confirm="", enabled=None, run_dir=RUN_DIR) -> Outcome:
    out = Outcome()
    changed = False
    try:
        enabled = LIFECYCLE_ENABLED if enabled is None else enabled
        text = q.render()
        _prepare_dir(run_dir)
        path = _write(run_dir, "quarantine.nft", text)
        members = member_counts(read)
        # The tables name the bridges by string, so they can (and at boot must) be installed before the networks or Docker exist.
        # Membership is diagnostic only. A failed install never removes protection.
        members_attached = True if members is None else any(members[n] for n in NETWORKS)
        want = expected_fingerprint(read, path)
        if not _ok(read(["nft", "-c", "-f", path])) or want is None:
            out.status = "check_failed"
            out.say("CHECK FAILED: the rules did not validate or the expected fingerprint could not be computed; nothing was changed")
            return out
        digest = _digest(text, want)
        out.say(f"plan digest {digest[:12]}; {'a member may be attached (or the networks are unreadable): installing only adds protection' if members_attached else 'no member attached'}")
        if not execute:
            out.status = "dry_run"
            out.say("DRY RUN: nothing was changed. Use --execute with --confirm <first 12 characters of the plan digest> to install.")
            return out
        if not enabled:
            out.say("REFUSED: install is disabled in this revision (LIFECYCLE_ENABLED is False); it needs the owner's separate approval")
            return out
        if confirm != digest[:12]:
            out.say("REFUSED: --confirm does not match the plan digest")
            return out
        changed = True
        r = read(["nft", "-f", path])
        if _ok(r) and installed_fingerprint(read) == want:
            out.status = "installed_verified"
            out.say("installed: both tables read back with exactly the expected fingerprint")
            return out
        out.say("READBACK MISMATCH or rejected transaction: re-applying once")
        r = read(["nft", "-f", path])
        if _ok(r) and installed_fingerprint(read) == want:
            out.status = "installed_verified"
            out.say("installed after one re-apply: both tables read back with exactly the expected fingerprint")
            return out
        raise RuntimeError("install not verified")
    except Exception as exc:                                    # noqa: BLE001 - contain; never escape after a change
        out.say(f"ERROR: {type(exc).__name__}")
        if not changed:
            return out
        out.status = "containment_unverified"
        out.say("CONTAINMENT UNVERIFIED: the quarantine could not be confirmed. No rollback or removal was attempted, "
                "regardless of the previously observed membership. Treat both bridges as UNPROTECTED, attach nothing further and re-check by hand.")
        return out


# ── release ──────────────────────────────────────────────────────────────────

def activation_digest(verified: str, expires: int) -> str:
    return hashlib.sha256(f"quarantine-release|{verified}|{expires}".encode()).hexdigest()


def endpoint_snapshot(read, plan, host_fp, ns_fp, layout_digest, *, readlink=os.readlink, gateway_running=False):
    """Read exact process, endpoint, and guard identities; never derive an approval here.

    `gateway_running` is only for the start tool's check after its own start: the Gateway must then be running inside the holder's
    kernel network namespace. Everywhere else it must never have started."""
    ids = [plan[k] for k in ("holder_id", "backend_id", "gateway_id")]
    if len(set(ids)) != 3 or not all(_FULL.fullmatch(i) for i in ids):
        raise ValueError("distinct exact container identities required")

    def containers():
        rows = []
        for ident in ids:
            data = _json(read(gate.DOCKER + ["inspect", "--type", "container", ident]))
            if not isinstance(data, list) or len(data) != 1 or data[0]["Id"] != ident:
                raise ValueError("container identity unreadable")
            row = data[0]
            if row["HostConfig"]["RestartPolicy"]["Name"] != "no":
                raise ValueError("restart policy drift")
            rows.append(row)
        holder, backend, gateway = rows
        identities = []
        for row in (holder, backend):
            st = row["State"]
            pid = st["Pid"]
            started = st["StartedAt"]
            if (st["Running"] is not True or st["Status"] != "running" or type(pid) is not int
                    or pid <= 1 or not isinstance(started, str) or not started
                    or started.startswith("0001-")):
                raise ValueError("endpoint process not verified")
            ns = gs._netns(readlink, str(pid))
            if ns is None:
                raise ValueError("namespace identity unreadable")
            identities.append(dict(id=row["Id"], pid=pid, started=started, netns=ns))
        if identities[0]["netns"] == identities[1]["netns"]:
            raise ValueError("backend and holder share namespace")
        st = gateway["State"]
        if gateway_running:
            pid = st["Pid"]
            as_expected = (st["Running"] is True and st["Status"] == "running" and type(pid) is int and pid > 1
                           and gs._netns(readlink, str(pid)) == identities[0]["netns"])
        else:
            as_expected = (st["Running"] is False and st["Status"] == "created" and st["Pid"] == 0
                           and st["StartedAt"] == "0001-01-01T00:00:00Z")
        if (not as_expected
                or gateway["HostConfig"]["NetworkMode"] != "container:" + ids[0]):
            raise ValueError("Gateway namespace or lifecycle drift")
        network = holder["NetworkSettings"]["Networks"][ibkr_egress.BROKER]["NetworkID"]
        if not _FULL.fullmatch(network):
            raise ValueError("broker network identity unreadable")
        return identities, network

    before, network = containers()
    actual, pid, iface = fa.collect_actual(read, network, ids[1], ids[0])
    facts = fa.collect_network_evidence(read, actual, ids[0], pid)
    if pid != str(before[0]["pid"]) or containers() != (before, network):
        raise ValueError("endpoint process changed during collection")
    return {"schema": 1, "processes": before, "gateway_id": ids[2], "network": network,
            "actual": actual, "holder_interface": iface, "network_evidence": facts,
            "host": host_fp, "namespace": ns_fp, "filter_layout": layout_digest}


def verify_endpoint_binding(read, plan, host_fp, ns_fp, layout_digest, *, owner_uid, lstat, readlink=os.readlink, path=None,
                            gateway_running=False):
    """Compare to the trusted receipt of the independently approved firewall plan.

    The future installer must bind its verified, rendered policy to these exact fields.
    This module cannot create/approve a receipt or release without it.
    """
    try:
        if not all(isinstance(v, str) and _FULL.fullmatch(v) for v in (host_fp, ns_fp, layout_digest)):
            return None
        raw = gate._bounded_trusted_bytes(path or ENDPOINT_BINDING, owner_uid, lstat, private=True)
        if raw is None:
            return None

        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate receipt key")
                result[key] = value
            return result

        recorded = json.loads(raw, object_pairs_hook=unique)
        actual = endpoint_snapshot(read, plan, host_fp, ns_fp, layout_digest, readlink=readlink, gateway_running=gateway_running)
        canonical = json.dumps(actual, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if json.dumps(recorded, sort_keys=True, separators=(",", ":"), allow_nan=False) != canonical:
            return None
        return hashlib.sha256(("quarantine-endpoints|" + canonical).encode()).hexdigest()
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, RuntimeError):
        return None


def verify_state(read, plan, *, owner_uid=0, lstat=os.lstat, want_fp=None, expect="present"):
    """(problems, verified digest). Fixed labels only. `plan` has holder_id, backend_id and gateway_id (full ids)."""
    problems = []
    got = state(read, want_fp)
    if got != expect:
        problems.append(f"quarantine is {got}, expected {expect}")
    approved = gate._approved(gate._read_text(gate.APPROVED_POLICY, owner_uid, lstat))
    docs = {}
    try:
        holder = _json(read(gate.DOCKER + ["inspect", "--type", "container", plan["holder_id"]]))
        backend = _json(read(gate.DOCKER + ["inspect", "--type", "container", plan["backend_id"]]))
        gateway = _json(read(gate.DOCKER + ["inspect", "--type", "container", plan["gateway_id"]]))
        holder, backend, gateway = (x[0] if isinstance(x, list) and len(x) == 1 and isinstance(x[0], dict) else None for x in (holder, backend, gateway))
    except Exception:                                           # noqa: BLE001
        holder = backend = gateway = None
    for label, rec, ident in (("holder", holder, plan["holder_id"]), ("backend", backend, plan["backend_id"]), ("gateway", gateway, plan["gateway_id"])):
        if rec is None or rec.get("Id") != ident:
            problems.append(f"{label} container unreadable or not the planned one")
    pid = None
    if holder is not None:
        st = holder.get("State") or {}
        pid = str(st.get("Pid", ""))
        if st.get("Running") is not True or _PID.fullmatch(pid) is None:
            problems.append("holder is not running")
    if gateway is not None:
        st = gateway.get("State") or {}
        if st.get("Status") != "created" or st.get("StartedAt") != "0001-01-01T00:00:00Z":
            problems.append("the Gateway is not a never-started created container")
    if backend is not None:
        env = (backend.get("Config") or {}).get("Env")
        env = env if isinstance(env, list) and all(isinstance(e, str) for e in env) else []
        for key in ("BROKER_WRITES_ENABLED", "EXECUTION_ENABLED"):
            if [e for e in env if e.startswith(key + "=")] != [key + "=false"]:
                problems.append(f"backend {key} is not exactly false")
    if not gate._trusted_file(gate.MARKER, owner_uid, lstat):
        problems.append("manual-start marker missing or untrusted")
    members = member_counts(read)
    if members is None or members[ibkr_egress.BROKER] != {plan["holder_id"], plan["backend_id"]} or members[ibkr_egress.EGRESS] != {plan["holder_id"]}:
        problems.append("network members are not exactly the planned ones")
    host_fp = ns_fp = None
    if approved is None:
        problems.append("approved policy file missing or malformed")
    elif pid:
        host_fp, ns_fp = fa.fingerprints(read, pid)
        if host_fp != approved["host"] or ns_fp != approved["namespace"]:
            problems.append("guard fingerprints are not the approved ones")
    layout_digest = None
    baseline = gate._bounded_trusted_bytes(FILTER_BASELINE, owner_uid, lstat, private=True)
    owned = gate._bounded_trusted_bytes(FILTER_OWNED, owner_uid, lstat, private=True)
    observed = read(["iptables", "-S"])
    if baseline is None or owned is None or not _ok(observed):
        problems.append("filter baseline, owned chain record or iptables state unavailable")
    else:
        try:
            layout_digest = layout.verify_installed(baseline.decode(), observed.stdout, owned.decode())
        except (ValueError, UnicodeDecodeError):
            problems.append("iptables filter layout does not verify")
    binding = verify_endpoint_binding(read, plan, host_fp, ns_fp, layout_digest, owner_uid=owner_uid, lstat=lstat)
    if binding is None:
        problems.append("approved live endpoint binding missing or mismatched")
    verified = hashlib.sha256(json.dumps([plan["holder_id"], plan["backend_id"], plan["gateway_id"], host_fp, ns_fp, layout_digest, pid, binding],
                                         sort_keys=True).encode()).hexdigest()
    return problems, (None if problems else verified)


def release(read=run, *, plan, execute=False, confirm="", clock=time.time, owner_uid=0, lstat=os.lstat, activation_file=ACTIVATION_FILE,
            enabled=None, run_dir=RUN_DIR, activation_draft=None, minutes=30) -> Outcome:
    out = Outcome()
    changed, text, want = False, q.render(), None
    try:
        enabled = LIFECYCLE_ENABLED if enabled is None else enabled
        _prepare_dir(run_dir)
        want = expected_fingerprint(read, _write(run_dir, "quarantine.nft", text))
        if want is None:
            out.status = "check_failed"
            out.say("CHECK FAILED: the expected quarantine fingerprint could not be computed; nothing was changed")
            return out
        problems, verified = verify_state(read, plan, owner_uid=owner_uid, lstat=lstat, want_fp=want, expect="present")
        if problems:
            out.say("REFUSED: " + "; ".join(problems))
            return out
        out.say(f"verified state {verified[:12]}: guards, filter layout, endpoint binding, members, never-started Gateway and disabled workload all check out")
        out.say(f"verified state digest {verified}")
        if activation_draft is not None:
            if execute:
                out.say("REFUSED: --draft-activation is a dry-run option; nothing was changed")
                return out
            try:
                expires = activation_drafts.write(activation_draft, lambda e: activation_digest(verified, e), minutes,
                                                  official_file=activation_file, owner_uid=owner_uid, lstat=lstat, clock=clock)
            except (ValueError, OSError) as exc:
                out.say(f"REFUSED: no draft was written: {exc if isinstance(exc, ValueError) else type(exc).__name__}")
                return out
            out.status = "dry_run"
            out.say(f"activation DRAFT written to {activation_draft}, expires at epoch {expires}; it approves nothing yet")
            out.say(f"after reading it, install it yourself: ln -T {activation_draft} {activation_file}")
            return out

        original_activation = None

        def authorised(label, v):
            nonlocal original_activation
            d, expires = gs._activation(activation_file, owner_uid, lstat)
            now = clock()
            if d is None:
                out.say(f"REFUSED ({label}): no valid owner activation file (root-owned, 0400/0600, two exact lines)")
            elif not now < expires <= now + gs.MAX_VALIDITY_SECONDS:
                out.say(f"REFUSED ({label}): the activation has expired, or is valid for more than one hour")
            elif d != activation_digest(v, expires):
                out.say(f"REFUSED ({label}): the activation does not bind this verified state")
            elif original_activation is not None and (d, expires) != original_activation:
                out.say(f"REFUSED ({label}): activation changed during release; require a new attempt")
            else:
                original_activation = (d, expires)
                return True
            return False
        if not authorised("first check", verified):
            return out
        if not execute:
            out.status = "dry_run"
            out.say("DRY RUN: nothing was changed. Use --execute with --confirm <first 12 characters of the verified-state digest> to release.")
            return out
        if not enabled:
            out.say("REFUSED: release is disabled in this revision (LIFECYCLE_ENABLED is False); it needs the owner's separate approval")
            return out
        if confirm != verified[:12]:
            out.say("REFUSED: --confirm does not match the verified-state digest")
            return out
        release_file = _write(run_dir, "release.nft", "".join(f"delete table {fam} {name}\n" for fam, name in TABLES))
        if not _ok(read(["nft", "-c", "-f", release_file])):
            out.status = "check_failed"
            out.say("CHECK FAILED: the release transaction did not validate; nothing was changed")
            return out
        problems2, verified2 = verify_state(read, plan, owner_uid=owner_uid, lstat=lstat, want_fp=want, expect="present")
        if problems2 or verified2 != verified:
            out.say("REFUSED: the state changed between the first check and the moment of releasing")
            return out
        if not authorised("immediately before releasing", verified2):
            return out
        changed = True
        r = read(["nft", "-f", release_file])
        problems3, verified3 = verify_state(read, plan, owner_uid=owner_uid, lstat=lstat, want_fp=want, expect="absent")
        if _ok(r) and not problems3 and verified3 == verified and authorised("after releasing", verified3):
            out.status = "released_verified"
            out.say("released: the two quarantine tables are gone and every check passed again; the Gateway start is still refused until its own gate and activation pass")
            approved = gate._approved(gate._read_text(gate.APPROVED_POLICY, owner_uid, lstat))
            out.say(EVIDENCE_PREFIX + json.dumps({"status": out.status, "state": verified3, "host": approved["host"],
                                                  "namespace": approved["namespace"], "released_at": int(clock())}, sort_keys=True))
            return out
        out.say("POST-RELEASE CHECK FAILED or ambiguous: re-establishing the quarantine")
        raise RuntimeError("post-release verification failed")
    except Exception as exc:                                    # noqa: BLE001 - after the first change, always re-establish containment
        out.say(f"ERROR: {type(exc).__name__}")
        if not changed:
            return out
        ok = _reinstall(read, run_dir, text, want)
        out.status = "release_reverted" if ok else "containment_unverified"
        out.say("REVERTED: the quarantine was re-installed and confirmed; the Gateway start stays refused" if ok else
                "CONTAINMENT UNVERIFIED: the quarantine could not be confirmed after a failed release. Treat both bridges as UNPROTECTED, "
                "attach and start nothing, and re-check by hand. Nothing here cancels orders.")
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["status", "install", "release"])
    ap.add_argument("--holder-id")
    ap.add_argument("--backend-id")
    ap.add_argument("--gateway-id")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--confirm", default="")
    ap.add_argument("--draft-activation", help="release dry run only: write a draft activation file to this new path")
    ap.add_argument("--minutes", type=int, default=30, help="validity of the drafted activation (1 to 60)")
    args = ap.parse_args(argv)
    if args.draft_activation and args.command != "release":
        ap.error("--draft-activation belongs to release")
    if os.geteuid() != 0:
        print("refused: run as root (it reads nft and the Docker socket).", file=sys.stderr)
        return 2
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("refused: another gateway gate, audit or firewall run holds the lock (or it cannot be taken).", file=sys.stderr)
        return 2
    try:
        if args.command == "status":
            lines = status()
            print("\n".join(lines))
            return 0 if lines[-1] == "RESULT: verified_present" else 1
        if args.command == "install":
            out = install(execute=args.execute, confirm=args.confirm)
        else:
            ids = {"holder_id": args.holder_id, "backend_id": args.backend_id, "gateway_id": args.gateway_id}
            if not all(isinstance(v, str) and _FULL.fullmatch(v) for v in ids.values()):
                print("refused: --holder-id, --backend-id and --gateway-id must be full 64-hex container ids")
                return 1
            out = release(plan=ids, execute=args.execute, confirm=args.confirm, activation_draft=args.draft_activation,
                          minutes=args.minutes)
    finally:
        os.close(fd)
    print("\n".join(out.lines))
    print(f"RESULT: {out.status}")
    return 0 if out.status in ("installed_verified", "released_verified", "dry_run") else 1


if __name__ == "__main__":
    sys.exit(main())
