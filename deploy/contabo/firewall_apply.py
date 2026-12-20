#!/usr/bin/env python3
"""G4 fail-closed host firewall apply tool for the Contabo private Gateway path (shipped DISABLED).

It installs, atomically, the three reviewed rule sets the isolation design needs and nothing else:

* host, ``inet olbos_ibkr_guard`` (``ibkr_egress.render``: the guard chains and the approved-destination set);
* host, ``bridge olbos_ibkr_l2`` (``ibkr_private_path.render``: backend -> Gateway TCP 4004 and the two scoped ARP pairs only,
  everything else on both dedicated bridges dropped);
* inside the idle holder's network namespace, ``inet olbos_ibkr_namespace`` (``ibkr_namespace_policy.render``).

It touches ONLY those three tables (never a global flush, never Docker's or Coolify's rules), never starts or stops a container, never
edits Compose, and never writes the approved-policy file the startup gate compares against: the fingerprints it prints are for the
owner to review and record by a separate, deliberate step.

DISABLED IN THIS REVISION. ``APPLY_ENABLED`` is False; flipping it is a reviewed change that needs the owner's separate approval. With
it False the tool can plan and report (a dry run: rendered-text digests, the fingerprints the rules would produce) but changes nothing.

An apply needs ALL of: root and the gate's exclusive lock; a reviewed expected endpoint inventory that equals a live inventory collected
read-only from Docker and the kernel (``ibkr_ops46_inventory.collect``: veth, MAC, IP, endpoint and network ids, exact two members,
internal bridge, IPv6 off), twice; a plan digest that binds every rendered text, the inventory, the destinations, the holder's process id
and kernel network-namespace identity; an owner activation file (root-owned, 0400/0600, no symlink, ``activate=<sha256>`` and
``expires=<epoch>``, in the future but at most one hour away) bound to that digest and read again with a fresh clock immediately before
acting; ``--execute`` and ``--confirm`` with the first twelve characters of the plan digest.

Before anything changes every rendered file is syntax-checked (``nft -c``) and the fingerprint the rules MUST produce is computed in a
throwaway network namespace. The current state of the three tables is snapshotted. After the apply the installed tables are read back and
must have exactly the expected fingerprints; any difference, or any error after the first change, restores the snapshots (or deletes a
table that did not exist) and confirms the restore by fingerprint. Only ``applied_verified`` exits 0; ``refused``, ``check_failed``
(nothing changed), ``rolled_back`` (restored and confirmed) and ``rollback_unverified`` (the restore could not be confirmed: treat the
firewall as UNKNOWN and re-audit by hand) all exit non-zero. An ambiguous result is never reported as success.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import gateway_start as gs
import gateway_startup_gate as gate
import ibkr_egress
import ibkr_namespace_policy
import ibkr_ops46_inventory
import ibkr_private_path
from ibkr_private_candidate import validate_private_networks

APPLY_ENABLED = False          # reviewed change + the owner's separate approval required to flip; asserted by tests
ACTIVATION_FILE = "/etc/olbos/firewall-activation"
RUN_DIR = "/run/olbos-fw-apply"
HOST_TABLES = (("inet", "olbos_ibkr_guard"), ("bridge", "olbos_ibkr_l2"))
NS_TABLES = (("inet", "olbos_ibkr_namespace"),)
ALL_TABLES = HOST_TABLES + NS_TABLES
STATUSES = ("refused", "check_failed", "applied_verified", "rolled_back", "rollback_unverified")
_FULL = re.compile(r"[0-9a-f]{64}")
_PID = re.compile(r"[1-9][0-9]{1,6}")
FILE_NAMES = ("host.nft", "ns.nft", "rollback-host.nft", "rollback-ns.nft")


def _file_ok(path) -> bool:
    """Only the four fixed file names in the private work directory (looked up when called, so a test can point it at a temp dir)."""
    return isinstance(path, str) and os.path.dirname(path) == RUN_DIR and os.path.basename(path) in FILE_NAMES
SCRATCH = ("import json,subprocess,sys\n"
           "subprocess.run(['nft','-f',sys.argv[1]],check=True,capture_output=True,text=True,timeout=30)\n"
           "docs=[json.loads(subprocess.run(['nft','-j','list','table',f,n],check=True,capture_output=True,text=True,timeout=30).stdout)"
           " for f,n in (('inet','olbos_ibkr_guard'),('bridge','olbos_ibkr_l2'),('inet','olbos_ibkr_namespace')) if "
           "subprocess.run(['nft','list','table',f,n],capture_output=True,text=True).returncode==0]\n"
           "print(json.dumps(docs))\n")


def _table(fam, name):
    return (fam, name) in ALL_TABLES


def _nft_allowed(rest: list) -> bool:
    if len(rest) == 3 and rest[:2] == ["-c", "-f"] or len(rest) == 2 and rest[0] == "-f":
        return _file_ok(rest[-1])
    if len(rest) == 4 and rest[0] in ("list", "delete") and rest[1] == "table":
        return _table(rest[2], rest[3])
    return len(rest) == 5 and rest[:3] == ["-j", "list", "table"] and _table(rest[3], rest[4])


def allowed(argv: list) -> bool:
    """Exact templates. Writes are only ``nft -f`` of a file in the private work directory, and ``nft delete table`` of one of the three."""
    if not argv or not all(isinstance(a, str) for a in argv):
        return False
    if argv[0] == "nsenter":
        if not (len(argv) > 5 and argv[1] == "-t" and _PID.fullmatch(argv[2]) and argv[3] == "-n"):
            return False
        inner = argv[4:]
        return (inner[0] == "nft" and _nft_allowed(inner[1:])) or inner == ["ip", "-j", "addr", "show"]
    if argv[0] == "nft":
        return _nft_allowed(argv[1:])
    if argv == ["ip", "-j", "-d", "link", "show"]:
        return True
    if argv[0] == "unshare":
        return len(argv) == 7 and argv[1:6] == ["--net", "python3", "-I", "-c", SCRATCH] and _file_ok(argv[6])
    if argv[:3] == gate.DOCKER:
        rest = argv[3:]
        return (len(rest) == 3 and rest[:2] == ["network", "inspect"] and _FULL.fullmatch(rest[2]) is not None) or (
            len(rest) == 4 and rest[:3] == ["inspect", "--type", "container"] and _FULL.fullmatch(rest[3]) is not None)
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


# ── the plan: pure, deterministic ────────────────────────────────────────────

REPLACE = "table {fam} {name}\ndelete table {fam} {name}\n"


def _atomic(text: str, fam: str, name: str) -> str:
    """Declare, delete and redefine in one transaction so a replace is never half-installed."""
    return REPLACE.format(fam=fam, name=name) + text


def build_texts(records, expected, actual, interface):
    """(host_text, ns_text): the exact files that would be loaded. Raises ValueError on any inventory drift or invalid destination."""
    backend, gateway = ibkr_private_path.inventory(expected, actual)
    egress = ibkr_egress.render(records)
    inet_part = egress[:egress.index("table bridge")]
    host = _atomic(inet_part, "inet", ibkr_egress.TABLE) + ibkr_private_path.render(expected, actual)
    roles = {"diag": backend, "gateway": gateway}
    ns = _atomic(ibkr_namespace_policy.render(records, expected=roles, actual=roles, interface=interface), "inet", ibkr_namespace_policy.TABLE)
    return host, ns


def plan_digest(host: str, ns: str, expected: dict, records, holder_pid: str, holder_netns: str, network_evidence=None) -> str:
    blob = json.dumps({"host": host, "ns": ns, "expected": expected, "records": records, "holder_pid": holder_pid, "holder_netns": holder_netns, "network_evidence": network_evidence},
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(("firewall-apply|" + blob).encode()).hexdigest()


def activation_digest(plan: str, expires: int) -> str:
    return hashlib.sha256(f"firewall-activate|{plan}|{expires}".encode()).hexdigest()


# ── live inventory (read-only) ───────────────────────────────────────────────

def collect_actual(read, network_id, backend_id, holder_id):
    """The live backend/holder endpoint inventory, read twice by ``ibkr_ops46_inventory.collect``. Returns (inventory, holder_pid,
    holder interface name)."""
    def inspect_network(nid):
        data = _json(read(gate.DOCKER + ["network", "inspect", nid]))
        if not (isinstance(data, list) and len(data) == 1):
            raise ValueError("network unreadable")
        return data[0]

    def inspect_container(cid):
        data = _json(read(gate.DOCKER + ["inspect", "--type", "container", cid]))
        if not (isinstance(data, list) and len(data) == 1):
            raise ValueError("container unreadable")
        return data[0]

    def links():
        data = _json(read(["ip", "-j", "-d", "link", "show"]))
        if not isinstance(data, list):
            raise ValueError("links unreadable")
        return data

    def peer_links(pid):
        if not isinstance(pid, int) or pid <= 1:
            raise ValueError("bad pid")
        data = _json(read(["nsenter", "-t", str(pid), "-n", "ip", "-j", "addr", "show"]))
        if not isinstance(data, list):
            raise ValueError("peer links unreadable")
        return data
    network = inspect_network(network_id)
    bridge = (network.get("Options") or {}).get("com.docker.network.bridge.name")
    roles = {"diag": backend_id, "gateway": holder_id}
    live = ibkr_ops46_inventory.collect(network_id, bridge, roles, inspect_network, inspect_container, links, peer_links)
    holder = inspect_container(holder_id)
    pid = holder["State"]["Pid"]
    mac, ip = live["gateway"]["mac"], live["gateway"]["ip"]
    iface = [x.get("ifname") for x in peer_links(pid) if x.get("address") == mac and ip in [a.get("local") for a in x.get("addr_info", [])]]
    if len(iface) != 1 or not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", str(iface[0])) or iface[0] == "lo":
        raise ValueError("holder interface not identified")
    return {"backend": live["diag"], "gateway": live["gateway"]}, str(pid), iface[0]


def collect_network_evidence(read, actual, holder_id, pid):
    """Read both dedicated network records and the holder's egress attachment twice.
    No caller-supplied network labels or extra interface permissions are trusted."""
    def inspect(args):
        data = _json(read(gate.DOCKER + args))
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
            raise ValueError("network evidence unreadable")
        return data[0]

    def once():
        holder = inspect(["inspect", "--type", "container", holder_id])
        if (holder.get("Id") != holder_id or holder["State"]["Running"] is not True
                or str(holder["State"]["Pid"]) != pid or holder["HostConfig"]["RestartPolicy"]["Name"] != "no"):
            raise ValueError("holder state drift")
        attached = holder["NetworkSettings"]["Networks"]
        if set(attached) != {ibkr_egress.BROKER, ibkr_egress.EGRESS}:
            raise ValueError("unexpected holder attachments")
        remote = attached[ibkr_egress.EGRESS]
        broker = attached[ibkr_egress.BROKER]
        if broker["NetworkID"] != actual["gateway"]["network"]:
            raise ValueError("broker attachment drift")
        if not _FULL.fullmatch(remote["NetworkID"]):
            raise ValueError("invalid egress network identity")
        nets = [inspect(["network", "inspect", nid]) for nid in (broker["NetworkID"], remote["NetworkID"])]
        facts = validate_private_networks(actual["backend"], actual["gateway"], nets)
        if (facts["egress_id"] != remote["NetworkID"] or facts["egress_endpoint"] != remote["EndpointID"]
                or facts["egress_mac"] != remote["MacAddress"]
                or facts["egress_address"].split("/")[0] != remote["IPAddress"]):
            raise ValueError("egress attachment disagreement")
        return facts

    first = once()
    if once() != first:
        raise ValueError("dedicated network evidence changed")
    return first


# ── applying ─────────────────────────────────────────────────────────────────

def _prefix(pid):
    return ["nsenter", "-t", pid, "-n"] if pid else []


def _docs(read, pid, tables):
    out = []
    for fam, name in tables:
        out.append(_json(read(_prefix(pid) + ["nft", "-j", "list", "table", fam, name])))
    return out


def fingerprints(read, holder_pid):
    """(host, namespace) fingerprints with the gate's own function, or None for a table that is absent or unreadable."""
    def one(pid, tables):
        docs = _docs(read, pid, tables)
        return gate._fingerprint_of(docs) if all(docs) else None
    return one(None, HOST_TABLES), one(holder_pid, NS_TABLES)


def expected_fingerprints(read, host_file, ns_file):
    """What the rules MUST produce: load each file in a throwaway network namespace and fingerprint the result there."""
    result = []
    for path, tables in ((host_file, HOST_TABLES), (ns_file, NS_TABLES)):
        docs = _json(read(["unshare", "--net", "python3", "-I", "-c", SCRATCH, path]))
        if not isinstance(docs, list) or len(docs) != len(tables):
            return None
        result.append(gate._fingerprint_of(docs))
    return tuple(result) if all(result) else None


def snapshots(read, holder_pid):
    """Current text of each table, or None when it does not exist. A read that fails for another reason raises."""
    snap = {}
    for fam, name in ALL_TABLES:
        pid = holder_pid if (fam, name) in NS_TABLES else None
        r = read(_prefix(pid) + ["nft", "list", "table", fam, name])
        if _ok(r):
            snap[(fam, name)] = r.stdout
        elif r is not None and r.returncode == 1 and "No such file" in (r.stderr or ""):
            snap[(fam, name)] = None
        else:
            raise RuntimeError("table state unreadable")
    return snap


class Outcome:
    def __init__(self):
        self.lines, self.status, self.fingerprints = [], "refused", None

    def say(self, text):
        self.lines.append(text)


def _write(directory, name, text):
    path = os.path.join(directory, name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    return path


def _prepare_dir(directory):
    os.makedirs(directory, mode=0o700, exist_ok=True)
    st = os.lstat(directory)
    if not (stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700):
        raise RuntimeError("work directory is not private")
    for entry in os.listdir(directory):
        os.unlink(os.path.join(directory, entry))


def _restore(read, holder_pid, snap, directory, out):
    """Put the three tables back as snapshotted (delete a table that did not exist), then confirm by reading them."""
    try:
        for fam, name in ALL_TABLES:
            pid = holder_pid if (fam, name) in NS_TABLES else None
            before = snap[(fam, name)]
            if before is None:
                read(_prefix(pid) + ["nft", "delete", "table", fam, name])
            else:
                file = _write(directory, "rollback-ns.nft" if pid else "rollback-host.nft", _atomic(before, fam, name))
                read(_prefix(pid) + ["nft", "-f", file])
                os.unlink(file)
        now = snapshots(read, holder_pid)
        confirmed = all((now[k] is None) == (snap[k] is None) for k in snap) and all(
            now[k] is None or _norm(now[k]) == _norm(snap[k]) for k in snap)
    except Exception:                                          # noqa: BLE001 - an unconfirmed restore is reported, never hidden
        confirmed = False
    return confirmed


def _norm(text):
    """Compare table text without the volatile handle comments."""
    return re.sub(r"\s*# handle \d+", "", text)


def apply(read=run, *, records, expected, network_id, backend_id, holder_id, execute=False, confirm="", clock=time.time, owner_uid=0,
          lstat=os.lstat, activation_file=ACTIVATION_FILE, enabled=None, readlink=os.readlink, run_dir=RUN_DIR) -> Outcome:
    out = Outcome()
    changed, snap, holder_pid = False, None, None
    try:
        enabled = APPLY_ENABLED if enabled is None else enabled

        def plan():
            actual, pid, iface = collect_actual(read, network_id, backend_id, holder_id)
            evidence = collect_network_evidence(read, actual, holder_id, pid)
            host, ns = build_texts(records, expected, actual, iface)
            netns = gs._netns(readlink, pid)
            if netns is None:
                raise ValueError("holder namespace unreadable")
            return host, ns, pid, plan_digest(host, ns, expected, records, pid, netns, evidence)

        host, ns, holder_pid, digest = plan()
        out.say(f"plan digest {digest[:12]}: live inventory equals the reviewed one; rules render and validate")

        def authorised(label, want):
            d, expires = gs._activation(activation_file, owner_uid, lstat)
            now = clock()
            if d is None:
                out.say(f"REFUSED ({label}): no valid owner activation file (root-owned, 0400/0600, two exact lines)")
            elif not now < expires <= now + gs.MAX_VALIDITY_SECONDS:
                out.say(f"REFUSED ({label}): the activation has expired, or is valid for more than one hour")
            elif d != activation_digest(want, expires):
                out.say(f"REFUSED ({label}): the activation does not bind this plan")
            else:
                return True
            return False
        if not authorised("first check", digest):
            return out
        if not execute:
            out.say("DRY RUN: nothing was changed. Use --execute with --confirm <first 12 characters of the plan digest> to apply.")
            return out
        if not enabled:
            out.say("REFUSED: applying is disabled in this revision (APPLY_ENABLED is False); it needs the owner's separate approval")
            return out
        if confirm != digest[:12]:
            out.say("REFUSED: --confirm does not match the plan digest")
            return out
        host2, ns2, pid2, digest2 = plan()
        if digest2 != digest:
            out.say("REFUSED: the plan changed between the first check and the moment of applying")
            return out
        if not authorised("immediately before applying", digest2):
            return out
        _prepare_dir(run_dir)
        host_file, ns_file = _write(run_dir, "host.nft", host), _write(run_dir, "ns.nft", ns)
        checks = [read(["nft", "-c", "-f", host_file]), read(_prefix(holder_pid) + ["nft", "-c", "-f", ns_file])]
        want = expected_fingerprints(read, host_file, ns_file)
        snap = snapshots(read, holder_pid)
        if not all(_ok(c) for c in checks) or want is None:
            out.status = "check_failed"
            out.say("CHECK FAILED: a rule file did not validate, or the expected fingerprint could not be computed; nothing was changed")
            return out
        changed = True
        r1 = read(["nft", "-f", host_file])
        r2 = read(_prefix(holder_pid) + ["nft", "-f", ns_file]) if _ok(r1) else None
        got = fingerprints(read, holder_pid)
        if _ok(r1) and _ok(r2) and got == want and None not in got:
            out.status, out.fingerprints = "applied_verified", {"host": got[0], "namespace": got[1]}
            out.say("applied: the installed tables read back with exactly the expected fingerprints")
            out.say(f"host={got[0]}")
            out.say(f"namespace={got[1]}")
            out.say("These are for the owner to review and record; this tool never writes the approved-policy file.")
            return out
        out.say("READBACK MISMATCH: the installed tables do not have the expected fingerprints")
        raise RuntimeError("readback mismatch")
    except Exception as exc:                                    # noqa: BLE001 - contain, never escape after a change
        out.say(f"ERROR: {type(exc).__name__}")
        if changed and snap is not None:
            ok = _restore(read, holder_pid, snap, run_dir, out)
            out.status = "rolled_back" if ok else "rollback_unverified"
            out.say("ROLLED BACK: the previous tables were restored and confirmed" if ok else
                    "ROLLBACK UNVERIFIED: the restore could not be confirmed. Treat the firewall as UNKNOWN and re-audit by hand "
                    "(nft list tables, the holder's namespace, the manual-start marker). Nothing here cancels orders.")
        elif changed:
            out.status = "rollback_unverified"
            out.say("ROLLBACK UNVERIFIED: a change was attempted before a snapshot existed. Treat the firewall as UNKNOWN and re-audit by hand.")
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--destinations", type=Path, required=True, help="reviewed destination records (JSON list)")
    ap.add_argument("--expected-inventory", type=Path, required=True, help='reviewed {"backend": {...}, "gateway": {...}} endpoints (JSON)')
    ap.add_argument("--network-id", required=True)
    ap.add_argument("--backend-id", required=True)
    ap.add_argument("--holder-id", required=True)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--confirm", default="")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    for value in (args.network_id, args.backend_id, args.holder_id):
        if not _FULL.fullmatch(value):
            print("refused: full 64-hex ids are required.", file=sys.stderr)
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
        outcome = apply(records=records, expected=expected, network_id=args.network_id, backend_id=args.backend_id,
                        holder_id=args.holder_id, execute=args.execute, confirm=args.confirm)
    finally:
        os.close(fd)
    print("\n".join(outcome.lines))
    return 0 if outcome.status == "applied_verified" else 1


if __name__ == "__main__":
    sys.exit(main())

