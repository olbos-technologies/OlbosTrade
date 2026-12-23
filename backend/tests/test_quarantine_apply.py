"""Quarantine lifecycle tool (deploy/contabo/quarantine_apply.py), shipped disabled: install, release and status against a scripted host."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import firewall_apply as fa  # noqa: E402
import gateway_startup_gate as gate  # noqa: E402
import ibkr_egress  # noqa: E402
import ibkr_pre_attach_quarantine as q  # noqa: E402
import quarantine_apply as qa  # noqa: E402
from test_ibkr_bridge_layout import BEFORE, INSTALLED, OWN  # noqa: E402

UID = os.getuid()
REAL_BINDING = qa.verify_endpoint_binding
HOLDER, BACKEND, GATEWAY = "1" * 64, "2" * 64, "3" * 64
PLAN = {"holder_id": HOLDER, "backend_id": BACKEND, "gateway_id": GATEWAY}
GOOD = {fam: f"table {fam} {q.TABLE} {{ GOOD }}\n" for fam, _ in qa.TABLES}
NOW = 1_800_000_000


def cp(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def doc(fam, name, version="good"):
    return {"nftables": [{"metainfo": {"version": "1"}}, {"table": {"family": fam, "name": name, "handle": 1, "v": version}}]}


class Host:
    """A scripted host. Every command must match the tool's allowlist or the test fails."""

    def __init__(self, tmp_path):
        self.tables = {t: None for t in qa.TABLES}               # quarantine tables: text or None
        self.members = {ibkr_egress.BROKER: {HOLDER, BACKEND}, ibkr_egress.EGRESS: {HOLDER}}
        self.members_unreadable = False
        self.containers = {
            HOLDER: {"Id": HOLDER, "State": {"Running": True, "Pid": 4242, "Status": "running", "StartedAt": "2026-12-21T01:00:00Z"}, "Config": {"Env": []}},
            BACKEND: {"Id": BACKEND, "State": {"Running": True, "Pid": 99, "Status": "running", "StartedAt": "2026-12-21T01:00:00Z"},
                      "Config": {"Env": ["BROKER_WRITES_ENABLED=false", "EXECUTION_ENABLED=false", "X=1"]}},
            GATEWAY: {"Id": GATEWAY, "State": {"Running": False, "Pid": 0, "Status": "created", "StartedAt": "0001-01-01T00:00:00Z"}, "Config": {"Env": []}},
        }
        self.guard = {"host": "same", "ns": "same"}
        self.iptables = INSTALLED
        self.nft_check_ok = True
        self.install_rc = 0                 # rc of `nft -f quarantine.nft`
        self.install_effect = "good"        # "good", "bad" (tables differ from the rendered ones), "none"
        self.release_rc = 0
        self.release_effect = "delete"      # "delete" or "none"
        self.hooks = []                     # callables run at the start of the next N commands: (predicate on argv, action)
        self.calls = []
        self.fail_reads_after_release = False
        self.released = False
        self.tmp = tmp_path

    def version(self, fam):
        return "good" if self.tables[(fam, q.TABLE)] == GOOD[fam] else "bad"

    def __call__(self, argv):
        assert qa.allowed(argv), argv
        self.calls.append(list(argv))
        for pred, action in list(self.hooks):
            if pred(argv):
                self.hooks.remove((pred, action))
                action(self)
        if self.fail_reads_after_release and self.released and argv[0] == "nft" and argv[1:3] == ["-j", "list"]:
            raise RuntimeError("boom")
        rest = argv[1:] if argv[0] == "nft" else None
        if argv[0] == "nsenter":
            return cp(0, json.dumps(doc(argv[8], argv[9], self.guard["ns"])))
        if argv[0] == "iptables":
            return cp(0, self.iptables)
        if argv[0] == "unshare":
            return cp(0, json.dumps([doc(f, q.TABLE) for f, _ in qa.TABLES]))
        if argv[0] == "docker":
            rest = argv[3:]
            if rest[0] == "network":
                if self.members_unreadable:
                    return cp(1)
                return cp(0, json.dumps([{"Containers": {m: {} for m in self.members[rest[2]]}}]))
            return cp(0, json.dumps([self.containers[rest[3]]]))
        if rest[0] == "-c":
            return cp(0 if self.nft_check_ok else 1)
        if rest[0] == "-f":
            name = os.path.basename(rest[1])
            if name == "quarantine.nft":
                if self.install_rc:
                    return cp(self.install_rc, err="rejected")
                if self.install_effect == "good":
                    self.tables = dict(GOOD_BY_KEY)
                elif self.install_effect == "bad":
                    self.tables = {t: f"table {t[0]} {q.TABLE} {{ TAMPERED }}\n" for t in qa.TABLES}
                return cp(0)
            if name == "release.nft":
                if self.release_rc:
                    return cp(self.release_rc, err="rejected")
                if self.release_effect == "delete":
                    self.tables = {t: None for t in qa.TABLES}
                    self.released = True
                return cp(0)
        if rest[0] == "delete":
            self.tables[(rest[2], rest[3])] = None
            return cp(0)
        if rest[0] == "list":
            text = self.tables.get((rest[2], rest[3]), "GUARD")
            return cp(0, text) if text is not None else cp(1, err="Error: No such file or directory")
        if rest[:2] == ["-j", "list"]:
            fam, name = rest[3], rest[4]
            if (fam, name) in qa.TABLES:
                if self.tables[(fam, name)] is None:
                    return cp(1, err="Error: No such file or directory")
                return cp(0, json.dumps(doc(fam, name, self.version(fam))))
            return cp(0, json.dumps(doc(fam, name, self.guard["host"])))
        raise AssertionError(argv)


GOOD_BY_KEY = {(fam, q.TABLE): GOOD[fam] for fam, _ in qa.TABLES}


def fp(version):
    return gate._fingerprint_of([doc("inet", "x", version)])


def rig(tmp_path, monkeypatch, *, quarantined=True):
    host = Host(tmp_path)
    if quarantined:
        host.tables = dict(GOOD_BY_KEY)
    run_dir = tmp_path / "run"
    monkeypatch.setattr(fa, "RUN_DIR", str(run_dir))
    monkeypatch.setattr(qa, "RUN_DIR", str(run_dir))
    files = tmp_path / "etc"
    files.mkdir(exist_ok=True)
    os.chmod(files, 0o755)

    def put(name, text, mode=0o600):
        p = files / name
        p.write_text(text)
        os.chmod(p, mode)
        return str(p)
    host_fp = fa.fingerprints(host, "4242")                        # what the scripted guards read as
    monkeypatch.setattr(gate, "APPROVED_POLICY", put("policy", f"host={host_fp[0]}\nnamespace={host_fp[1]}\n"))
    monkeypatch.setattr(gate, "MARKER", put("marker", "", 0o644))
    monkeypatch.setattr(qa, "FILTER_BASELINE", put("baseline", BEFORE))
    monkeypatch.setattr(qa, "FILTER_OWNED", put("owned", OWN))
    monkeypatch.setattr(qa, "verify_endpoint_binding", lambda *args, **kwargs: "b" * 64)
    return host, files, put, run_dir


def activation(put, verified, expires=NOW + 1800):
    return put("activation", f"activate={qa.activation_digest(verified, expires)}\nexpires={expires}\n")


def verified_digest(host):
    problems, verified = qa.verify_state(host, PLAN, owner_uid=UID, want_fp=qa.expected_fingerprint(host, _qfile(host)), expect="present")
    assert not problems, problems
    return verified


def _qfile(host):
    d = pathlib.Path(qa.RUN_DIR)
    d.mkdir(mode=0o700, exist_ok=True)
    p = d / "probe.nft"
    p.write_text("x")
    qa.FILE_NAMES = ("quarantine.nft", "release.nft", "probe.nft")
    return str(p)


@pytest.fixture(autouse=True)
def restore_names():
    names = qa.FILE_NAMES
    yield
    qa.FILE_NAMES = names


def do_release(host, put, tmp_path, *, enabled=True, execute=True, confirm=None, activation_expires=NOW + 1800, act=True, **kw):
    verified = verified_digest(host)
    qa.FILE_NAMES = ("quarantine.nft", "release.nft", "probe.nft")
    path = activation(put, verified, activation_expires) if act else str(tmp_path / "missing")
    return qa.release(host, plan=PLAN, execute=execute, confirm=verified[:12] if confirm is None else confirm, clock=lambda: NOW, owner_uid=UID,
                      activation_file=path, enabled=enabled, run_dir=qa.RUN_DIR, **kw), verified


# ── the constant, the allowlist and what the tool can touch ──────────────────────────────────────────────────────────

def test_the_lifecycle_ships_disabled():
    assert qa.LIFECYCLE_ENABLED is False


def test_the_command_allowlist_is_exact():
    d = qa.RUN_DIR
    good = [["nft", "-f", f"{d}/quarantine.nft"], ["nft", "-c", "-f", f"{d}/release.nft"], ["nft", "list", "table", "inet", q.TABLE],
            ["nft", "-j", "list", "table", "inet", "olbos_ibkr_guard"], ["iptables", "-S"],
            ["nsenter", "-t", "4242", "-n", "nft", "-j", "list", "table", "inet", "olbos_ibkr_namespace"],
            gate.DOCKER + ["network", "inspect", ibkr_egress.BROKER], gate.DOCKER + ["inspect", "--type", "container", "a" * 64]]
    for argv in good:
        assert qa.allowed(argv), argv
    bad = [["nft", "delete", "table", "bridge", q.TABLE], ["nft", "-f", f"{d}/rollback.nft"], ["nft", "-f", "/tmp/x.nft"], ["nft", "-f", f"{d}/other.nft"], ["nft", "flush", "ruleset"], ["nft", "delete", "table", "inet", "olbos_ibkr_guard"],
           ["nft", "delete", "table", "inet", "filter"], ["iptables", "-F"], ["iptables", "-D", "FORWARD", "1"], ["nft", "-f", f"{d}/quarantine.nft", "x"],
           gate.DOCKER + ["start", "a" * 64], gate.DOCKER + ["stop", "a" * 64], gate.DOCKER + ["network", "rm", ibkr_egress.BROKER],
           gate.DOCKER + ["network", "inspect", "bridge"], gate.DOCKER + ["inspect", "--type", "container", "short"],
           ["nsenter", "-t", "4242", "-n", "nft", "delete", "table", "inet", "olbos_ibkr_namespace"], ["sh", "-c", "true"], [], None]
    for argv in bad:
        assert not qa.allowed(argv), argv


def test_it_only_ever_writes_the_two_quarantine_files_and_never_starts_anything(tmp_path, monkeypatch):
    host, _, put, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    qa.install(host, execute=True, confirm=_confirm(host, run_dir), enabled=True, run_dir=str(run_dir))
    joined = " ".join(" ".join(c) for c in host.calls)
    for banned in ("docker start", "docker stop", "docker rm", "flush", "olbos_ibkr_guard\n", "iptables -F", "sysctl"):
        assert banned not in joined
    writes = [c for c in host.calls if c[0] == "nft" and c[1] in ("-f", "delete")]
    assert writes and all(os.path.basename(c[-1]) == "quarantine.nft" or c[-1] == q.TABLE for c in writes)


def _confirm(host, run_dir):
    out = qa.install(host, execute=False, enabled=True, run_dir=str(run_dir))
    assert out.status == "dry_run"
    return out.lines[0].split()[2].rstrip(";")


# ── status ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_status_is_read_only_and_reports_the_state_and_members(tmp_path, monkeypatch):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    lines = qa.status(host, str(run_dir))
    assert "quarantine: absent" in lines[0] and any("2 member(s)" in l for l in lines) and lines[-1] == "RESULT: containment_unverified"
    assert not [c for c in host.calls if c[0] == "nft" and c[1] in ("-f", "delete")]
    host.tables = dict(GOOD_BY_KEY)
    assert "quarantine: present" in qa.status(host, str(run_dir))[0]
    assert qa.status(host, str(run_dir))[-1] == "RESULT: verified_present"
    host.tables[("inet", q.TABLE)] = "table inet x { TAMPERED }\n"
    assert "quarantine: other" in qa.status(host, str(run_dir))[0]
    host.members_unreadable = True
    lines = qa.status(host, str(run_dir))
    assert "networks: unreadable" in lines and lines[-1] == "RESULT: containment_unverified"


# ── install ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_install_is_disabled_by_default_and_a_dry_run_changes_nothing(tmp_path, monkeypatch):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    out = qa.install(host, execute=True, confirm="x" * 12, run_dir=str(run_dir))                   # enabled=None -> LIFECYCLE_ENABLED False
    assert out.status == "refused" and "LIFECYCLE_ENABLED is False" in "\n".join(out.lines)
    assert host.tables == {t: None for t in qa.TABLES}
    dry = qa.install(host, execute=False, enabled=True, run_dir=str(run_dir))
    assert dry.status == "dry_run" and host.tables == {t: None for t in qa.TABLES}


def test_install_needs_the_exact_confirmation_and_a_validating_ruleset(tmp_path, monkeypatch):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    assert qa.install(host, execute=True, confirm="000000000000", enabled=True, run_dir=str(run_dir)).status == "refused"
    host.nft_check_ok = False
    out = qa.install(host, execute=True, confirm="000000000000", enabled=True, run_dir=str(run_dir))
    assert out.status == "check_failed" and host.tables == {t: None for t in qa.TABLES}


@pytest.mark.parametrize("members_unreadable,networks_empty", [(False, True), (False, False), (True, False)])
def test_a_verified_install_works_with_or_without_endpoints_attached(tmp_path, monkeypatch, members_unreadable, networks_empty):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    host.members_unreadable = members_unreadable
    if networks_empty:
        host.members = {n: set() for n in qa.NETWORKS}
    out = qa.install(host, execute=True, confirm=_confirm(host, run_dir), enabled=True, run_dir=str(run_dir))
    assert out.status == "installed_verified" and host.tables == GOOD_BY_KEY


def test_a_first_readback_difference_is_re_applied_once(tmp_path, monkeypatch):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    host.install_effect = "bad"
    seen = {"n": 0}

    def second_apply(argv):
        if argv[:2] == ["nft", "-f"]:
            seen["n"] += 1
            return seen["n"] == 2                                  # the re-apply, not the first transaction
        return False
    host.hooks.append((second_apply, lambda h: setattr(h, "install_effect", "good")))
    out = qa.install(host, execute=True, confirm=_confirm(host, run_dir), enabled=True, run_dir=str(run_dir))
    assert out.status == "installed_verified" and "one re-apply" in "\n".join(out.lines)


@pytest.mark.parametrize("late_member", [False, True])
def test_failed_install_never_removes_quarantine_even_if_initially_empty(tmp_path, monkeypatch, late_member):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    host.members = {n: set() for n in qa.NETWORKS}
    host.install_effect = "bad"
    confirm = _confirm(host, run_dir)
    if late_member:
        host.hooks.append((lambda a: a[:2] == ["nft", "-f"],
                           lambda h: h.members[ibkr_egress.BROKER].add(HOLDER)))
    out = qa.install(host, execute=True, confirm=confirm, enabled=True, run_dir=str(run_dir))
    assert out.status == "containment_unverified"
    assert all(v is not None for v in host.tables.values())
    assert not [c for c in host.calls if c[:2] == ["nft", "delete"]]
    assert not [c for c in host.calls if os.path.basename(c[-1]) == "rollback.nft"]


@pytest.mark.parametrize("effect", [{"install_effect": "bad"}, {"install_rc": 1}])
def test_an_unverifiable_install_with_a_member_attached_removes_nothing(tmp_path, monkeypatch, effect):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    before = dict(host.tables)
    for k, v in effect.items():
        setattr(host, k, v)
    out = qa.install(host, execute=True, confirm=_confirm(host, run_dir), enabled=True, run_dir=str(run_dir))
    assert out.status == "containment_unverified" and "UNPROTECTED" in "\n".join(out.lines)
    assert not [c for c in host.calls if c[0] == "nft" and c[1] == "delete"]
    assert not [c for c in host.calls if os.path.basename(c[-1]) == "rollback.nft"]
    if effect.get("install_rc"):
        assert host.tables == before                                                       # a rejected transaction changes nothing


def test_failed_install_with_unreadable_membership_removes_nothing(tmp_path, monkeypatch):
    host, _, _, run_dir = rig(tmp_path, monkeypatch, quarantined=False)
    host.members_unreadable = True
    host.install_effect = "bad"
    out = qa.install(host, execute=True, confirm=_confirm(host, run_dir), enabled=True, run_dir=str(run_dir))
    assert out.status == "containment_unverified"
    assert all(v is not None for v in host.tables.values())
    assert not [c for c in host.calls if c[:2] == ["nft", "delete"]]


# ── release ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_fully_verified_release_deletes_only_the_two_tables_and_reverifies(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    out, _ = do_release(host, put, tmp_path)
    assert out.status == "released_verified" and host.tables == {t: None for t in qa.TABLES}
    release_cmds = [c for c in host.calls if c[0] == "nft" and c[1] == "-f"]
    assert [os.path.basename(c[-1]) for c in release_cmds] == ["release.nft"]
    assert "Gateway start is still refused" in "\n".join(out.lines)


def test_release_is_disabled_by_default_and_a_dry_run_changes_nothing(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    out, _ = do_release(host, put, tmp_path, enabled=None)
    assert out.status == "refused" and "LIFECYCLE_ENABLED is False" in "\n".join(out.lines) and host.tables == GOOD_BY_KEY
    out, _ = do_release(host, put, tmp_path, execute=False)
    assert out.status == "dry_run" and host.tables == GOOD_BY_KEY


@pytest.mark.parametrize("breakage", [
    lambda h: h.containers[GATEWAY]["State"].update(Status="exited"),
    lambda h: h.containers[GATEWAY]["State"].update(StartedAt="2026-12-21T02:00:00Z"),
    lambda h: h.containers[HOLDER]["State"].update(Running=False),
    lambda h: h.containers[BACKEND]["Config"].update(Env=["BROKER_WRITES_ENABLED=true", "EXECUTION_ENABLED=false"]),
    lambda h: h.containers[BACKEND]["Config"].update(Env=["EXECUTION_ENABLED=false"]),
    lambda h: h.containers[BACKEND]["Config"].update(Env=["BROKER_WRITES_ENABLED=false", "EXECUTION_ENABLED=false", "EXECUTION_ENABLED=true"]),
    lambda h: h.members[ibkr_egress.BROKER].add("9" * 64),
    lambda h: h.members[ibkr_egress.EGRESS].add(BACKEND),
    lambda h: setattr(h, "members_unreadable", True),
    lambda h: h.guard.update(host="drifted"),
    lambda h: h.guard.update(ns="drifted"),
    lambda h: setattr(h, "iptables", INSTALLED.replace("-i unrelated", "-i another")),
    lambda h: setattr(h, "iptables", BEFORE),
    lambda h: h.tables.update({("bridge", q.TABLE): None}),
    lambda h: h.tables.update({("inet", q.TABLE): "table inet x { TAMPERED }\n"}),
])
def test_any_failed_precondition_refuses_and_changes_nothing(tmp_path, monkeypatch, breakage):
    host, _, put, run_dir = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    breakage(host)
    before = dict(host.tables)
    out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW, owner_uid=UID,
                     activation_file=activation(put, verified), enabled=True, run_dir=qa.RUN_DIR)
    assert out.status == "refused" and host.tables == before
    assert not [c for c in host.calls if c[0] == "nft" and c[1] in ("-f", "delete") and os.path.basename(c[-1]) == "release.nft"]


@pytest.mark.parametrize("what", ["marker", "policy", "baseline", "owned", "loose_baseline"])
def test_missing_marker_policy_or_filter_records_refuse(tmp_path, monkeypatch, what):
    host, files, put, _ = rig(tmp_path, monkeypatch)
    want = qa.expected_fingerprint(host, _qfile(host))
    assert not qa.verify_state(host, PLAN, owner_uid=UID, want_fp=want)[0]                  # the control passes
    if what == "marker":
        os.remove(gate.MARKER)
    elif what == "policy":
        os.remove(gate.APPROVED_POLICY)
    elif what == "baseline":
        os.remove(qa.FILTER_BASELINE)
    elif what == "owned":
        os.remove(qa.FILTER_OWNED)
    else:
        os.chmod(qa.FILTER_BASELINE, 0o644)                                                 # a loose record is not trusted
    assert qa.verify_state(host, PLAN, owner_uid=UID, want_fp=want)[0]


@pytest.mark.parametrize("make", ["missing", "expired", "too_long", "wrong_digest", "wrong_state"])
def test_the_activation_must_bind_this_verified_state(tmp_path, monkeypatch, make):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    expires = {"expired": NOW - 1, "too_long": NOW + 7200}.get(make, NOW + 1800)
    if make == "missing":
        path = str(tmp_path / "none")
    elif make == "wrong_digest":
        path = put("activation", f"activate={'0' * 64}\nexpires={expires}\n")
    elif make == "wrong_state":
        path = activation(put, "f" * 64, expires)
    else:
        path = activation(put, verified, expires)
    out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW, owner_uid=UID, activation_file=path, enabled=True,
                     run_dir=qa.RUN_DIR)
    assert out.status == "refused" and host.tables == GOOD_BY_KEY
    assert "(first check)" in "\n".join(out.lines)                                           # refused at the first look, not only at the last


def test_the_confirmation_must_match_the_verified_state(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    out, _ = do_release(host, put, tmp_path, confirm="0" * 12)
    assert out.status == "refused" and "--confirm" in "\n".join(out.lines) and host.tables == GOOD_BY_KEY


def test_a_state_change_between_the_two_checks_refuses(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    activation(put, verified)
    seen = {"n": 0}

    def drift(h):
        h.guard["host"] = "drifted"
    # the second full verification begins with the same first command as the first; arm the hook on its second occurrence
    host.calls.clear()
    first = {"seen": 0}

    def predicate(argv):
        if argv[:5] == gate.DOCKER + ["inspect", "--type"] and argv[-1] == HOLDER:
            first["seen"] += 1
            return first["seen"] == 2
        return False
    host.hooks.append((predicate, drift))
    out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW, owner_uid=UID,
                     activation_file=str(tmp_path / "etc" / "activation"), enabled=True, run_dir=qa.RUN_DIR)
    assert out.status == "refused" and "changed between the first check" in "\n".join(out.lines) and host.tables == GOOD_BY_KEY


def test_a_post_release_difference_re_installs_the_quarantine(tmp_path, monkeypatch):
    for drift in (lambda h: h.guard.update(host="drifted"), lambda h: h.containers[GATEWAY]["State"].update(Status="running", StartedAt="2026-12-21T03:00:00Z"),
                  lambda h: h.members[ibkr_egress.BROKER].add("9" * 64), lambda h: h.containers[BACKEND]["Config"].update(Env=["EXECUTION_ENABLED=true"])):
        host, _, put, _ = rig(tmp_path, monkeypatch)
        verified = verified_digest(host)
        host.hooks.append((lambda a: a[:2] == ["nft", "-f"] and os.path.basename(a[-1]) == "release.nft", lambda h: None))
        host.release_effect = "delete"
        # drift appears right after the release transaction
        host.hooks.append((lambda a, h=host: h.released and a[0] == "docker", drift))
        out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW, owner_uid=UID,
                         activation_file=activation(put, verified), enabled=True, run_dir=qa.RUN_DIR)
        assert out.status == "release_reverted" and host.tables == GOOD_BY_KEY and "start stays refused" in "\n".join(out.lines)


def test_a_rejected_release_transaction_or_a_read_error_after_it_re_establishes_containment(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    host.release_rc = 1
    out, _ = do_release(host, put, tmp_path)
    assert out.status == "release_reverted" and host.tables == GOOD_BY_KEY
    host, _, put, _ = rig(tmp_path, monkeypatch)
    host.fail_reads_after_release = True
    out, _ = do_release(host, put, tmp_path)
    # every read after the release raises, so neither the check nor the confirmation of the re-install can succeed: never reported as released
    assert out.status == "containment_unverified" and "UNPROTECTED" in "\n".join(out.lines)


def test_a_failed_reinstall_after_a_failed_release_says_containment_unverified(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    host.hooks.append((lambda a, h=host: h.released and a[0] == "docker", lambda h: h.guard.update(host="drifted")))
    monkeypatch.setattr(qa, "_reinstall", lambda *a, **k: False)
    out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW, owner_uid=UID,
                     activation_file=activation(put, verified), enabled=True, run_dir=qa.RUN_DIR)
    assert out.status == "containment_unverified" and "UNPROTECTED" in "\n".join(out.lines)


def test_release_never_starts_a_container_or_touches_another_table(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    do_release(host, put, tmp_path)
    joined = " ".join(" ".join(c) for c in host.calls)
    assert "docker start" not in joined and "docker stop" not in joined and "flush" not in joined
    for c in host.calls:
        if c[0] == "nft" and c[1] in ("-f", "delete"):
            assert os.path.basename(c[-1]) in ("quarantine.nft", "release.nft") or c[-1] == q.TABLE


def test_main_refuses_without_root_and_a_release_needs_full_ids(capsys, monkeypatch):
    if os.geteuid() != 0:
        assert qa.main(["status"]) == 2
    monkeypatch.setattr(qa.os, "geteuid", lambda: 0)
    monkeypatch.setattr(qa.gate, "locked", lambda: os.open(os.devnull, os.O_RDONLY))
    assert qa.main(["release", "--holder-id", "short", "--backend-id", BACKEND, "--gateway-id", GATEWAY]) == 1
    assert "full 64-hex" in capsys.readouterr().out


def test_an_activation_revoked_after_the_first_check_stops_the_release_at_the_last_moment(tmp_path, monkeypatch):
    host, files, put, _ = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    path = activation(put, verified)
    seen = {"n": 0}

    def second_verification(argv):
        if argv[:5] == gate.DOCKER + ["inspect", "--type"] and argv[-1] == HOLDER:
            seen["n"] += 1
            return seen["n"] == 2
        return False
    host.hooks.append((second_verification, lambda h: os.remove(path)))                      # the owner revokes it in between
    out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW, owner_uid=UID, activation_file=path, enabled=True,
                     run_dir=qa.RUN_DIR)
    assert out.status == "refused" and "immediately before releasing" in "\n".join(out.lines) and host.tables == GOOD_BY_KEY


@pytest.mark.parametrize("which", ["host", "namespace"])
def test_the_guard_fingerprints_must_equal_the_approved_ones_not_merely_stay_the_same(tmp_path, monkeypatch, which):
    host, files, put, _ = rig(tmp_path, monkeypatch)
    want = qa.expected_fingerprint(host, _qfile(host))
    assert not qa.verify_state(host, PLAN, owner_uid=UID, want_fp=want)[0]
    h, n = fa.fingerprints(host, "4242")
    put("policy", f"host={'0' * 64 if which == 'host' else h}\nnamespace={'0' * 64 if which == 'namespace' else n}\n")
    problems, verified = qa.verify_state(host, PLAN, owner_uid=UID, want_fp=want)
    assert "guard fingerprints are not the approved ones" in problems and verified is None


@pytest.mark.parametrize("stage", ["syntax_check", "release"])
@pytest.mark.parametrize("change", ["revoke", "expire", "replace"])
def test_release_authorisation_must_remain_current_and_unchanged(tmp_path, monkeypatch, stage, change):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    path = activation(put, verified)
    now = [NOW]

    def mutate(h):
        if change == "revoke":
            os.remove(path)
        elif change == "expire":
            now[0] = NOW + 1800
        else:
            activation(put, verified, NOW + 900)

    def at_stage(argv):
        prefix = ["nft", "-c", "-f"] if stage == "syntax_check" else ["nft", "-f"]
        return argv[:len(prefix)] == prefix and os.path.basename(argv[-1]) == "release.nft"

    host.hooks.append((at_stage, mutate))
    out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: now[0], owner_uid=UID,
                     activation_file=path, enabled=True, run_dir=qa.RUN_DIR)
    assert out.status == ("refused" if stage == "syntax_check" else "release_reverted")
    assert host.tables == GOOD_BY_KEY
    assert any(a[:2] == ["nft", "-f"] and os.path.basename(a[-1]) == "release.nft" for a in host.calls) == (stage == "release")


@pytest.mark.parametrize("result,expected", [("verified_present", 0), ("containment_unverified", 1)])
def test_status_cli_exit_signals_verified_containment_only(monkeypatch, capsys, result, expected):
    monkeypatch.setattr(qa.os, "geteuid", lambda: 0)
    monkeypatch.setattr(qa.gate, "locked", lambda: os.open(os.devnull, os.O_RDONLY))
    monkeypatch.setattr(qa, "status", lambda: ["RESULT: " + result])
    assert qa.main(["status"]) == expected
    assert "RESULT: " + result in capsys.readouterr().out


def test_the_real_nft_lab_is_wired_into_ci_and_stays_synthetic():
    root = pathlib.Path(__file__).resolve().parents[2]
    ci = (root / ".github/workflows/ci.yml").read_text()
    assert "unshare --net --mount --propagation private python3 deploy/contabo/quarantine_apply_lab.py" in ci
    lab = (root / "deploy/contabo/quarantine_apply_lab.py").read_text()
    assert "isolated outer network namespace required" in lab and "docker" not in lab.lower().replace("no docker", "")
    for banned in ("subprocess.run([\"docker\"", "ibkr-gateway", "systemctl"):
        assert banned not in lab


def test_the_start_firewall_and_gate_locks_are_untouched_by_this_tool():
    import firewall_apply
    import gateway_start
    assert gateway_start.START_ENABLED is False and firewall_apply.APPLY_ENABLED is False and qa.LIFECYCLE_ENABLED is False
    for module in ("firewall_apply.py", "gateway_start.py", "gateway_startup_gate.py"):
        assert "quarantine_apply" not in (pathlib.Path(qa.__file__).parent / module).read_text()


# Endpoint-binding tests use the same production verifier with a scripted inventory.
def test_release_endpoint_receipt_required_and_exact(monkeypatch, tmp_path):
    host = Host(tmp_path)
    for row in host.containers.values():
        row["HostConfig"] = {"RestartPolicy": {"Name": "no"}}
    host.containers[GATEWAY]["HostConfig"]["NetworkMode"] = "container:" + HOLDER
    host.containers[HOLDER]["NetworkSettings"] = {"Networks": {ibkr_egress.BROKER: {"NetworkID": "4" * 64}}}
    endpoint = {"backend": {"veth": "veth1"}, "gateway": {"veth": "veth2"}}
    monkeypatch.setattr(fa, "collect_actual", lambda *a: (endpoint, "4242", "eth0"))
    monkeypatch.setattr(fa, "collect_network_evidence", lambda *a: {"egress_id": "5" * 64})
    readlink = lambda p: "net:[1]" if "/4242/" in p else "net:[2]"
    guards = ("a" * 64, "b" * 64, "c" * 64)
    def verify():
        return qa.verify_endpoint_binding(host, PLAN, *guards, owner_uid=UID, lstat=os.lstat, readlink=readlink)
    record = qa.endpoint_snapshot(host, PLAN, *guards, readlink=readlink)
    monkeypatch.setattr(gate, "_bounded_trusted_bytes", lambda *a, **k: None)
    assert verify() is None
    monkeypatch.setattr(gate, "_bounded_trusted_bytes", lambda *a, **k: json.dumps(record).encode())
    assert verify()
    # Snapshot contains copied scalar identity values. Drift is refused.
    host.containers[BACKEND]["State"]["Pid"] = 100
    assert verify() is None
    host.containers[BACKEND]["State"]["Pid"] = 99
    host.containers[GATEWAY]["HostConfig"]["NetworkMode"] = "bridge"
    assert verify() is None
    host.containers[GATEWAY]["HostConfig"]["NetworkMode"] = "container:" + HOLDER
    host.containers[HOLDER]["HostConfig"]["RestartPolicy"]["Name"] = "always"
    assert verify() is None
    host.containers[HOLDER]["HostConfig"]["RestartPolicy"]["Name"] = "no"
    monkeypatch.setattr(fa, "collect_actual", lambda *a: ({"backend": {"veth": "changed"}, "gateway": {"veth": "veth2"}}, "4242", "eth0"))
    assert verify() is None


def test_endpoint_drift_blocks_release_before_delete(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    monkeypatch.setattr(qa, "verify_endpoint_binding", lambda *a, **k: None)
    out = qa.release(host, plan=PLAN, execute=True, enabled=True, run_dir=qa.RUN_DIR)
    assert out.status == "refused"
    assert any("approved live endpoint binding missing or mismatched" in line for line in out.lines)        # the refusal, not the success message
    assert not any(c[:2] == ["nft", "-f"] for c in host.calls)


def test_endpoint_reads_are_exact_and_read_only():
    assert qa.allowed(["ip", "-j", "-d", "link", "show"])
    assert qa.allowed(["nsenter", "-t", "4242", "-n", "ip", "-j", "addr", "show"])
    assert qa.allowed(gate.DOCKER + ["network", "inspect", "4" * 64])
    assert not qa.allowed(["ip", "link", "set", "eth0", "down"])
    assert not qa.allowed(["nsenter", "-t", "4242", "-n", "ip", "addr", "flush", "dev", "eth0"])


@pytest.mark.parametrize("stage", ["before", "after"])
def test_endpoint_binding_drift_during_release_restores_containment(tmp_path, monkeypatch, stage):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    path = activation(put, verified)
    calls = 0
    def binding(*args, **kwargs):
        nonlocal calls
        calls += 1
        return ("b" * 64 if calls < (2 if stage == "before" else 3) else "c" * 64)
    monkeypatch.setattr(qa, "verify_endpoint_binding", binding)
    out = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW,
                     owner_uid=UID, activation_file=path, enabled=True, run_dir=qa.RUN_DIR)
    assert out.status == ("refused" if stage == "before" else "release_reverted")
    assert host.tables == GOOD_BY_KEY


def _binding_host(tmp_path, monkeypatch):
    host = Host(tmp_path)
    for row in host.containers.values():
        row["HostConfig"] = {"RestartPolicy": {"Name": "no"}}
    host.containers[GATEWAY]["HostConfig"]["NetworkMode"] = "container:" + HOLDER
    host.containers[HOLDER]["NetworkSettings"] = {"Networks": {ibkr_egress.BROKER: {"NetworkID": "4" * 64}}}
    monkeypatch.setattr(fa, "collect_actual", lambda *a: ({"backend": {"veth": "veth1"}, "gateway": {"veth": "veth2"}}, "4242", "eth0"))
    monkeypatch.setattr(fa, "collect_network_evidence", lambda *a: {"egress_id": "5" * 64})
    return host


GUARDS = ("a" * 64, "b" * 64, "c" * 64)


def test_a_missing_receipt_adds_the_refusal_through_the_real_verify_state(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    monkeypatch.setattr(qa, "verify_endpoint_binding", REAL_BINDING)                      # undo the fixture's stand-in: use the production verifier
    monkeypatch.setattr(qa, "ENDPOINT_BINDING", str(tmp_path / "no-receipt.json"))
    problems, verified = qa.verify_state(host, PLAN, owner_uid=UID, want_fp=qa.expected_fingerprint(host, _qfile(host)))
    assert "approved live endpoint binding missing or mismatched" in problems and verified is None


@pytest.mark.parametrize("break_it,reason", [
    (lambda h: h.containers[BACKEND]["State"].update(Running=False), "endpoint process not verified"),
    (lambda h: h.containers[HOLDER]["State"].update(StartedAt="0001-01-01T00:00:00Z"), "endpoint process not verified"),
    (lambda h: h.containers[HOLDER]["State"].update(Pid=1), "endpoint process not verified"),
    (lambda h: h.containers[GATEWAY]["State"].update(Pid=7), "Gateway namespace or lifecycle drift"),
    (lambda h: h.containers[HOLDER]["HostConfig"].update(RestartPolicy={"Name": "unless-stopped"}), "restart policy drift"),
    (lambda h: h.containers[BACKEND]["HostConfig"].update(RestartPolicy={"Name": "always"}), "restart policy drift"),
])
def test_endpoint_snapshot_refuses_each_unsafe_identity(tmp_path, monkeypatch, break_it, reason):
    host = _binding_host(tmp_path, monkeypatch)
    assert qa.endpoint_snapshot(host, PLAN, *GUARDS, readlink=lambda p: "net:[1]" if "/4242/" in p else "net:[2]")
    break_it(host)
    with pytest.raises(ValueError, match=reason):
        qa.endpoint_snapshot(host, PLAN, *GUARDS, readlink=lambda p: "net:[1]" if "/4242/" in p else "net:[2]")


def test_backend_and_holder_must_not_share_a_namespace_and_the_ids_must_be_distinct(tmp_path, monkeypatch):
    host = _binding_host(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="share namespace"):
        qa.endpoint_snapshot(host, PLAN, *GUARDS, readlink=lambda p: "net:[1]")
    for plan in ({**PLAN, "gateway_id": HOLDER}, {**PLAN, "backend_id": "short"}):
        with pytest.raises(ValueError, match="distinct exact container identities"):
            qa.endpoint_snapshot(host, plan, *GUARDS, readlink=lambda p: "net:[1]" if "/4242/" in p else "net:[2]")


def test_a_process_that_changes_while_the_snapshot_is_collected_is_refused(tmp_path, monkeypatch):
    host = _binding_host(tmp_path, monkeypatch)
    seen = {"n": 0}

    def change(argv):
        if argv[:5] == gate.DOCKER + ["inspect", "--type"] and argv[-1] == BACKEND:
            seen["n"] += 1
            return seen["n"] == 2                                                          # the second full read of the containers
        return False
    host.hooks.append((change, lambda h: h.containers[BACKEND]["State"].update(Pid=555)))
    with pytest.raises(ValueError, match="changed during collection"):
        qa.endpoint_snapshot(host, PLAN, *GUARDS, readlink=lambda p: "net:[1]" if "/4242/" in p else "net:[2]")


def test_a_network_record_without_a_containers_field_is_unreadable_not_empty(tmp_path, monkeypatch):
    host, _, _, _ = rig(tmp_path, monkeypatch)

    def read(argv):
        return cp(0, json.dumps([{}])) if argv[3:5] == ["network", "inspect"] else host(argv)
    assert qa.member_counts(read) is None
    assert qa.member_counts(host) is not None


# ── drafting the release activation ─────────────────────────────────────────────────────────────────────────────────

def _draft(host, path, **kw):
    kw.setdefault("activation_file", str(pathlib.Path(qa.RUN_DIR).parent / "official" / "activation"))
    return qa.release(host, plan=PLAN, clock=lambda: NOW, owner_uid=UID, run_dir=qa.RUN_DIR, activation_draft=path, **kw)


def test_the_dry_run_drafts_an_activation_that_releases_once_the_owner_installs_it(tmp_path, monkeypatch):
    host, _, _, run_dir = rig(tmp_path, monkeypatch)
    verified = verified_digest(host)
    drafts = tmp_path / "drafts"
    drafts.mkdir(mode=0o700)
    path = str(drafts / "release-activation")
    official = tmp_path / "official"
    official.mkdir(mode=0o700)
    out = _draft(host, path, activation_file=str(official / "activation"), minutes=10)
    assert out.status == "dry_run" and host.tables == GOOD_BY_KEY and f"verified state digest {verified}" in "\n".join(out.lines)
    assert pathlib.Path(path).read_text() == f"activate={qa.activation_digest(verified, NOW + 600)}\nexpires={NOW + 600}\n"
    assert oct(os.stat(path).st_mode & 0o777) == "0o400" and not (official / "activation").exists()
    os.link(path, official / "activation")                                                  # the owner's own step
    done = qa.release(host, plan=PLAN, execute=True, confirm=verified[:12], clock=lambda: NOW, owner_uid=UID,
                      activation_file=str(official / "activation"), enabled=True, run_dir=qa.RUN_DIR)
    assert done.status == "released_verified"


@pytest.mark.parametrize("make", ["execute", "official_dir", "exists", "too_long", "failed_check"])
def test_a_draft_is_refused_and_nothing_changes(tmp_path, monkeypatch, make):
    host, _, _, _ = rig(tmp_path, monkeypatch)
    drafts = tmp_path / "drafts"
    drafts.mkdir(mode=0o700)
    path = drafts / "release-activation"
    kw = {"activation_file": str(tmp_path / "official" / "activation"), "enabled": True}
    if make == "execute":
        kw.update(execute=True, confirm=verified_digest(host)[:12])
    elif make == "official_dir":
        kw["activation_file"] = str(drafts / "activation")
    elif make == "exists":
        path.write_text("mine")
    elif make == "too_long":
        kw["minutes"] = 61
    else:
        host.guard.update(host="drifted")
    before = dict(host.tables)
    out = _draft(host, str(path), **kw)
    assert out.status == "refused" and host.tables == before
    assert path.read_text() == "mine" if make == "exists" else not path.exists()


def test_the_command_line_drafts_only_for_release(monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    for command in ("status", "install"):
        with pytest.raises(SystemExit):
            qa.main([command, "--draft-activation", "/x"])
    assert "--draft-activation belongs to release" in capsys.readouterr().err


def test_a_verified_release_prints_the_record_the_cutover_gate_takes(tmp_path, monkeypatch):
    host, _, put, _ = rig(tmp_path, monkeypatch)
    out, verified = do_release(host, put, tmp_path)
    lines = [line for line in out.lines if line.startswith(qa.EVIDENCE_PREFIX)]
    record = json.loads(lines[0].removeprefix(qa.EVIDENCE_PREFIX))
    approved = gate._approved(pathlib.Path(gate.APPROVED_POLICY).read_text().strip())
    assert len(lines) == 1 and record == {"status": "released_verified", "state": verified, "host": approved["host"],
                                          "namespace": approved["namespace"], "released_at": NOW}
    (tmp_path / "again").mkdir()
    again, _, put_again, _ = rig(tmp_path / "again", monkeypatch)
    out, _ = do_release(again, put_again, tmp_path / "again", execute=False)
    assert not [line for line in out.lines if line.startswith(qa.EVIDENCE_PREFIX)]
