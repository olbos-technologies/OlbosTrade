"""G4 fail-closed firewall apply tool (deploy/contabo/firewall_apply.py), driven against a scripted fake of nft, Docker and the kernel.

The fake keeps a table store per namespace (host / holder) keyed by the TEXT loaded, so a fingerprint equals the expected one exactly
when the same text was installed. Nothing real is ever applied."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import firewall_apply as fa  # noqa: E402
import gateway_start as gs  # noqa: E402
import gateway_startup_gate as gate  # noqa: E402

UID = os.getuid()
NOW = 1_800_000_000
NET, BACKEND, HOLDER = "a" * 64, "b" * 64, "c" * 64
EGRESS_ID = "e" * 64
HOLDER_PID = "4242"
HOLDER_NS = "net:[4026531840]"
RECORDS = [{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}]


def endpoints():
    return {role: dict(id=cid, network=NET, endpoint=str(i) * 64, veth=f"veth{i}", mac=f"02:00:00:00:00:0{i}", ip=f"10.45.0.{i}")
            for role, cid, i in (("backend", BACKEND, 2), ("gateway", HOLDER, 3))}


def out(stdout="", rc=0, stderr=""):
    return SimpleNamespace(stdout=stdout, returncode=rc, stderr=stderr)


class System:
    """nft + docker + ip for one host and one holder namespace."""
    def __init__(self, run_dir):
        self.run_dir = str(run_dir)
        self.tables = {}                       # (ns or "host", fam, name) -> section text
        self.calls, self.fail_apply, self.fail_second_apply, self.bad_syntax = [], False, False, False
        self.corrupt_after_apply = False
        self.apply_count = 0
        self.fail_restore = False
        ep = endpoints()
        self.net = dict(Name=fa.ibkr_egress.BROKER, Id=NET, Driver="bridge", Scope="local", Internal=True, EnableIPv6=False,
                        Options={"com.docker.network.bridge.name": "olbosibkr0", "com.docker.network.bridge.enable_icc": "false"},
                        IPAM={"Config":[{"Subnet":"10.45.0.0/24"}]}, Containers={})
        remote = dict(EndpointID="7"*64, MacAddress="02:00:00:00:01:03", IPv4Address="10.46.0.3/24")
        self.egress = dict(Name=fa.ibkr_egress.EGRESS, Id=EGRESS_ID, Driver="bridge", Scope="local", Internal=False, EnableIPv6=False,
                           Options={"com.docker.network.bridge.name":"olbosibkr1","com.docker.network.bridge.enable_icc":"false"},
                           IPAM={"Config":[{"Subnet":"10.46.0.0/24"}]}, Containers={HOLDER:remote})
        self.cs, self.host_links, self.peers = {}, [], {}
        for n, (role, cid) in enumerate((("backend", BACKEND), ("gateway", HOLDER))):
            e = ep[role]
            self.net["Containers"][cid] = dict(EndpointID=e["endpoint"], MacAddress=e["mac"], IPv4Address=e["ip"] + "/24")
            pid = int(HOLDER_PID) if role == "gateway" else 4000
            self.cs[cid] = dict(Id=cid, State=dict(Running=True, Pid=pid), HostConfig=dict(RestartPolicy=dict(Name="no")),
                                NetworkSettings=dict(Networks={fa.ibkr_egress.BROKER: dict(NetworkID=NET, EndpointID=e["endpoint"], MacAddress=e["mac"],
                                                                              IPAddress=e["ip"])}))
            self.host_links.append(dict(ifindex=20 + n, link_index=30 + n, master="olbosibkr0", ifname=e["veth"], linkinfo=dict(info_kind="veth")))
            self.peers[pid] = [dict(ifindex=30 + n, link_index=20 + n, ifname="eth1", address=e["mac"],
                                    addr_info=[dict(family="inet", local=e["ip"])])]
        self.cs[HOLDER]["NetworkSettings"]["Networks"][fa.ibkr_egress.EGRESS] = dict(NetworkID=EGRESS_ID, EndpointID=remote["EndpointID"], MacAddress=remote["MacAddress"], IPAddress="10.46.0.3")

    # -- the fake kernel
    @staticmethod
    def sections(text):
        found = {}
        starts = [(m.start(), m.group(1), m.group(2)) for m in re.finditer(r"(?m)^table (\w+) (\w+) \{", text)]
        for i, (start, fam, name) in enumerate(starts):
            end = starts[i + 1][0] if i + 1 < len(starts) else len(text)
            nxt = re.search(r"(?m)^(table|delete table) ", text[start + 1:end])
            found[(fam, name)] = text[start:end if not nxt else start + 1 + nxt.start()].strip()
        return found

    def doc(self, fam, name, section):
        h = hashlib.sha256(section.encode()).hexdigest()
        return {"nftables": [{"metainfo": {"version": "1"}}, {"table": {"family": fam, "name": name, "handle": 7}},
                             {"rule": {"family": fam, "table": name, "chain": "c", "handle": 9, "expr": [{"match": h}]}}]}

    def key(self, argv):
        if argv[0] == "nsenter":
            return "ns", argv[4:]
        return "host", argv

    def __call__(self, argv):
        assert fa.allowed(argv), argv
        self.calls.append(list(argv))
        where, a = self.key(argv)
        if a[0] == "nft":
            return self.nft(where, a[1:])
        if a[0] == "unshare":
            text = pathlib.Path(a[6]).read_text()
            return out(json.dumps([self.doc(f, n, s) for (f, n), s in self.sections(text).items()]))
        if a[0] == "ip":
            if where == "ns":
                return out(json.dumps(self.peers[int(argv[2])]))
            return out(json.dumps(self.host_links))
        if a[3] == "network":
            return out(json.dumps([self.net if a[-1] == NET else self.egress]))
        return out(json.dumps([self.cs[a[-1]]]))

    def nft(self, where, a):
        if a[0] in ("-c", "-f"):
            path = a[-1]
            text = pathlib.Path(path).read_text()
            if a[0] == "-c":
                return out(rc=1) if self.bad_syntax else out()
            is_restore = os.path.basename(path).startswith("rollback")
            if is_restore and self.fail_restore:
                return out(rc=1)
            if not is_restore:
                self.apply_count += 1
                if self.fail_apply or (self.fail_second_apply and self.apply_count == 2):
                    return out(rc=1)
            for (fam, name), section in self.sections(text).items():
                self.tables[(where, fam, name)] = section + ("\n#corrupt" if self.corrupt_after_apply and not is_restore else "")
            return out()
        if a[0] == "list" or a[:2] == ["-j", "list"]:
            fam, name = (a[2], a[3]) if a[0] == "list" else (a[3], a[4])
            section = self.tables.get((where, fam, name))
            if section is None:
                return out(rc=1, stderr="Error: No such file or directory")
            return out(section) if a[0] == "list" else out(json.dumps(self.doc(fam, name, section)))
        if a[0] == "delete":
            if self.fail_restore:
                return out(rc=1)
            self.tables.pop((where, a[2], a[3]), None)
            return out()
        raise AssertionError(a)


def activation(tmp_path, digest, *, expires=NOW + 600, mode=0o600, text=None):
    path = tmp_path / "activation"
    path.write_text(text if text is not None else f"activate={fa.activation_digest(digest, expires)}\nexpires={expires}\n")
    os.chmod(path, mode)
    return str(path)


def readlink(path):
    if path == f"/proc/{HOLDER_PID}/ns/net":
        return HOLDER_NS
    raise FileNotFoundError(path)


@pytest.fixture
def env(tmp_path, monkeypatch):
    run_dir = tmp_path / "work"
    monkeypatch.setattr(fa, "RUN_DIR", str(run_dir))
    system = System(run_dir)
    digest = plan_digest(system)
    return SimpleNamespace(tmp=tmp_path, system=system, run_dir=str(run_dir), digest=digest)


def plan_digest(system):
    actual, pid, iface = fa.collect_actual(system, NET, BACKEND, HOLDER)
    host, ns = fa.build_texts(RECORDS, endpoints(), actual, iface)
    return fa.plan_digest(host, ns, endpoints(), RECORDS, pid, HOLDER_NS, fa.collect_network_evidence(system, actual, HOLDER, pid))


def run(env, *, execute=True, confirm=None, enabled=True, act=None, clock=lambda: NOW, expected=None, read=None, link=None, **kw):
    return fa.apply(read or env.system, records=RECORDS, expected=expected or endpoints(), network_id=NET, backend_id=BACKEND,
                    holder_id=HOLDER, execute=execute, confirm=env.digest[:12] if confirm is None else confirm, clock=clock, owner_uid=UID,
                    activation_file=act or activation(env.tmp, env.digest), enabled=enabled, readlink=link or readlink, run_dir=env.run_dir, **kw)


def text(o):
    return "\n".join(o.lines)


# ── shipped disabled ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_tool_ships_disabled_and_the_default_apply_changes_nothing(env):
    assert fa.APPLY_ENABLED is False and re.search(r"(?m)^APPLY_ENABLED = False\b", pathlib.Path(fa.__file__).read_text())
    out_ = fa.apply(env.system, records=RECORDS, expected=endpoints(), network_id=NET, backend_id=BACKEND, holder_id=HOLDER, execute=True,
                    confirm=env.digest[:12], clock=lambda: NOW, owner_uid=UID, activation_file=activation(env.tmp, env.digest),
                    readlink=readlink, run_dir=env.run_dir)                      # enabled=None -> APPLY_ENABLED (False)
    assert out_.status == "refused" and "disabled in this revision" in text(out_) and env.system.tables == {}
    assert not any(c[:2] == ["nft", "-f"] or c[-3:-1] == ["nft", "-f"] for c in env.system.calls)


def test_a_dry_run_plans_and_validates_but_never_loads_a_rule(env):
    o = run(env, execute=False)
    assert o.status == "refused" and "DRY RUN" in text(o) and env.system.tables == {}
    assert not [c for c in env.system.calls if "-f" in c and "-c" not in c and c[0] != "unshare" and "ip" not in c]


# ── the successful path ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_verified_apply_installs_exactly_the_three_tables_and_prints_fingerprints(env):
    o = run(env)
    assert o.status == "applied_verified", text(o)
    assert set(env.system.tables) == {("host", "inet", "olbos_ibkr_guard"), ("host", "bridge", "olbos_ibkr_l2"), ("ns", "inet", "olbos_ibkr_namespace")}
    assert re.fullmatch(r"[0-9a-f]{64}", o.fingerprints["host"]) and re.fullmatch(r"[0-9a-f]{64}", o.fingerprints["namespace"])
    assert f"host={o.fingerprints['host']}" in text(o) and "never writes the approved-policy file" in text(o)
    # the fingerprints are exactly what the startup gate will compute, so the owner can record them
    assert gate.installed_policy_fingerprint(env.system) == o.fingerprints["host"]
    assert gate.namespace_policy_fingerprint(env.system, HOLDER_PID) == o.fingerprints["namespace"]


def test_the_rendered_files_replace_atomically_and_contain_the_reviewed_rules(env):
    host, ns = fa.build_texts(RECORDS, endpoints(), *[x for x in fa.collect_actual(env.system, NET, BACKEND, HOLDER)][::2])
    assert host.startswith("table inet olbos_ibkr_guard\ndelete table inet olbos_ibkr_guard\ntable inet olbos_ibkr_guard {")
    assert "table bridge olbos_ibkr_l2\ndelete table bridge olbos_ibkr_l2\ntable bridge olbos_ibkr_l2 {" in host
    assert "tcp dport 4004 ct state { new, established }" in host and "arp operation reply" in host and "8.17.22.31" in host
    assert ns.startswith("table inet olbos_ibkr_namespace\ndelete table inet olbos_ibkr_namespace\n")
    assert ns.count("policy drop") >= 2 and 'iifname "eth1"' in ns


def test_a_second_apply_is_idempotent(env):
    assert run(env).status == "applied_verified"
    before = dict(env.system.tables)
    env.system.apply_count = 0
    assert run(env, act=activation(env.tmp / "again" if (env.tmp / "again").mkdir() is None else env.tmp, env.digest)).status == "applied_verified"
    assert env.system.tables == before


# ── refusals before anything changes ────────────────────────────────────────────────────────────────────────────────────

def _no_load(env):
    return not [c for c in env.system.calls if (c[-2:-1] == ["-f"] and "-c" not in c) and c[0] != "unshare"] and env.system.tables == {}


@pytest.mark.parametrize("make", [
    lambda e: str(e.tmp / "missing"),
    lambda e: activation(e.tmp, e.digest, expires=NOW - 1),
    lambda e: activation(e.tmp, e.digest, expires=NOW + 3601),
    lambda e: activation(e.tmp, "0" * 64),
    lambda e: activation(e.tmp, e.digest, mode=0o644),
    lambda e: activation(e.tmp, e.digest, text="activate=" + "a" * 64 + "\n"),
    lambda e: activation(e.tmp, e.digest, text=""),
])
def test_a_missing_expired_unbound_or_exposed_activation_loads_nothing(env, make):
    o = run(env, act=make(env))
    assert o.status == "refused" and _no_load(env)


def test_the_confirmation_must_match_the_plan_digest(env):
    for confirm in ("", "x" * 12, env.digest[:11], env.digest):
        o = run(env, confirm=confirm)
        assert o.status == "refused" and _no_load(env), confirm


def test_inventory_drift_or_a_bad_destination_refuses(env):
    drift = endpoints()
    drift["backend"]["mac"] = "02:00:00:00:00:99"
    assert run(env, expected=drift).status == "refused" and _no_load(env)
    env.system.net["Containers"]["d" * 64] = {}                       # a third member on the broker bridge
    o = run(env)
    assert o.status == "refused" and "ERROR" in text(o) and _no_load(env)


def test_a_different_holder_kernel_namespace_voids_the_activation(env):
    o = run(env, link=lambda p: "net:[1]")                      # the activation was issued for another namespace identity
    assert o.status == "refused" and "does not bind" in text(o) and _no_load(env)
    o = run(env, link=lambda p: (_ for _ in ()).throw(OSError()))   # unreadable namespace
    assert o.status == "refused" and _no_load(env)


def test_a_changed_destination_record_changes_the_plan_digest_and_voids_the_activation(env):
    other = [{"hostname": "ndc1.ibllc.com", "ipv4": "8.17.22.31"}]
    o = fa.apply(env.system, records=other, expected=endpoints(), network_id=NET, backend_id=BACKEND, holder_id=HOLDER, execute=True,
                 confirm=env.digest[:12], clock=lambda: NOW, owner_uid=UID, activation_file=activation(env.tmp, env.digest), enabled=True,
                 readlink=readlink, run_dir=env.run_dir)
    assert o.status == "refused" and "does not bind" in text(o) and _no_load(env)


def test_expiry_during_the_second_planning_pass_stops_the_apply(env):
    ticks = {"n": 0}

    def clock():
        ticks["n"] += 1
        return NOW if ticks["n"] == 1 else NOW + 7200                    # the fresh read before acting is past the expiry
    o = run(env, clock=clock)
    assert o.status == "refused" and "immediately before applying" in text(o) and env.system.tables == {}


def test_a_syntax_failure_changes_nothing(env):
    env.system.bad_syntax = True
    o = run(env)
    assert o.status == "check_failed" and env.system.tables == {} and "nothing was changed" in text(o)


def test_an_unreadable_expected_fingerprint_changes_nothing(env):
    real = env.system

    def broken(argv):
        return out(rc=1) if argv[0] == "unshare" else real(argv)
    o = run(env, read=broken)
    assert o.status == "check_failed" and real.tables == {}


def test_a_failure_to_snapshot_changes_nothing(env):
    real = env.system

    def broken(argv):
        if argv[:2] == ["nft", "list"] or (argv[0] == "nsenter" and argv[4:6] == ["nft", "list"]):
            return out(rc=2, stderr="Error: permission denied")
        return real(argv)
    o = run(env, read=broken)
    assert o.status in ("refused", "check_failed", "rollback_unverified") and real.tables == {}
    assert o.status != "applied_verified"


# ── rollback ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def seed(env):
    for key in (("host", "inet", "olbos_ibkr_guard"), ("host", "bridge", "olbos_ibkr_l2")):
        env.system.tables[key] = f"table {key[1]} {key[2]} {{\n  old rules\n}}"
    return dict(env.system.tables)


def test_a_failed_host_apply_leaves_the_previous_tables_in_place(env):
    before = seed(env)
    env.system.fail_apply = True
    o = run(env)
    assert o.status == "rolled_back" and env.system.tables == before and "restored and confirmed" in text(o)


def test_a_failed_namespace_apply_rolls_back_the_host_tables_too(env):
    before = seed(env)
    env.system.fail_second_apply = True
    o = run(env)
    assert o.status == "rolled_back" and env.system.tables == before          # host restored, namespace table absent again


def test_readback_that_does_not_match_the_expected_fingerprints_rolls_back(env):
    before = seed(env)
    env.system.corrupt_after_apply = True
    o = run(env)
    assert o.status == "rolled_back" and env.system.tables == before and "READBACK MISMATCH" in text(o)


def test_a_rollback_that_cannot_be_confirmed_is_reported_loudly_and_is_not_success(env):
    seed(env)
    env.system.corrupt_after_apply = True
    env.system.fail_restore = True
    o = run(env)
    assert o.status == "rollback_unverified" and "UNKNOWN" in text(o) and "re-audit by hand" in text(o)


def test_tables_that_did_not_exist_are_deleted_on_rollback(env):
    env.system.fail_second_apply = True
    o = run(env)
    assert o.status == "rolled_back" and env.system.tables == {}
    assert any(c[-4:] == ["nft", "delete", "table", "inet"] or "delete" in c for c in env.system.calls)


# ── command safety ──────────────────────────────────────────────────────────────────────────────────────────────────────

def test_only_the_exact_templates_can_run(env):
    d = fa.RUN_DIR
    assert d == env.run_dir
    ok = [["nft", "-c", "-f", f"{d}/host.nft"], ["nft", "-f", f"{d}/host.nft"], ["nft", "list", "table", "inet", "olbos_ibkr_guard"],
          ["nft", "-j", "list", "table", "bridge", "olbos_ibkr_l2"], ["nft", "delete", "table", "inet", "olbos_ibkr_namespace"],
          ["nsenter", "-t", "4242", "-n", "nft", "-f", f"{d}/ns.nft"], ["nsenter", "-t", "4242", "-n", "ip", "-j", "addr", "show"],
          ["ip", "-j", "-d", "link", "show"], ["unshare", "--net", "python3", "-I", "-c", fa.SCRATCH, f"{d}/host.nft"],
          gate.DOCKER + ["network", "inspect", NET], gate.DOCKER + ["inspect", "--type", "container", HOLDER]]
    for argv in ok:
        assert fa.allowed(argv), argv
    bad = [["nft", "flush", "ruleset"], ["nft", "-f", "/etc/nftables.conf"], ["nft", "-f", f"{d}/../x.nft"], ["nft", "-f", f"{d}/other.nft"],
           ["nft", "delete", "table", "inet", "filter"], ["nft", "delete", "table", "ip", "nat"], ["nft", "list", "ruleset"],
           ["nsenter", "-t", "1x", "-n", "nft", "-f", f"{d}/ns.nft"], ["nsenter", "-t", "4242", "-m", "nft", "-f", f"{d}/ns.nft"],
           ["nsenter", "-t", "4242", "-n", "sh", "-c", "id"], ["ip", "link", "del", "x"], ["unshare", "--net", "sh", f"{d}/host.nft"],
           ["unshare", "--net", "python3", "-I", "-c", "print(1)", f"{d}/host.nft"], gate.DOCKER + ["network", "inspect", "x"],
           gate.DOCKER + ["run", "x"], gate.DOCKER + ["stop", HOLDER], gate.DOCKER + ["rm", "-f", HOLDER], ["docker", "ps"], [], ["nft"]]
    for argv in bad:
        assert not fa.allowed(argv), argv
    with pytest.raises(PermissionError):
        fa.run(["nft", "flush", "ruleset"])


def test_the_tool_never_touches_containers_or_other_tables(env):
    run(env)
    for c in env.system.calls:
        assert c[0] != "docker" or c[3] in ("inspect", "network")
        assert "flush" not in c and "ruleset" not in c and "stop" not in c and "start" not in c and "rm" not in c
    src = pathlib.Path(fa.__file__).read_text()
    code = re.sub(r'"[^"\n]*"', '""', src.split('"""', 2)[2])
    for banned in ("flush", "docker stop", "os.system", "shell=True", "write_text", "/etc/olbos/gateway-policy"):
        assert banned not in code, banned
    assert code.count("subprocess.run(") == 1


def test_the_work_directory_must_be_private_and_is_emptied(tmp_path):
    d = tmp_path / "w"
    fa._prepare_dir(str(d))
    (d / "stale.nft").write_text("x")
    fa._prepare_dir(str(d))
    assert os.listdir(d) == []
    os.chmod(d, 0o755)
    with pytest.raises(RuntimeError):
        fa._prepare_dir(str(d))
    path = fa._write(str(tmp_path), "f.nft", "x")
    with pytest.raises(FileExistsError):
        fa._write(str(tmp_path), "f.nft", "y")
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"


def test_collect_actual_requires_the_exact_inventory(env):
    actual, pid, iface = fa.collect_actual(env.system, NET, BACKEND, HOLDER)
    assert actual == endpoints() and pid == HOLDER_PID and iface == "eth1"
    env.system.peers[int(HOLDER_PID)][0]["ifname"] = "lo"
    with pytest.raises(ValueError):
        fa.collect_actual(env.system, NET, BACKEND, HOLDER)
    env.system.peers[int(HOLDER_PID)][0]["ifname"] = "eth1"
    env.system.net["Internal"] = False
    with pytest.raises(ValueError):
        fa.collect_actual(env.system, NET, BACKEND, HOLDER)


@pytest.mark.parametrize("status,code", [("applied_verified", 0), ("refused", 1), ("check_failed", 1), ("rolled_back", 1), ("rollback_unverified", 1)])
def test_only_a_verified_apply_exits_zero(tmp_path, monkeypatch, status, code):
    (tmp_path / "d.json").write_text("[]")
    (tmp_path / "e.json").write_text("{}")
    monkeypatch.setattr(fa.os, "geteuid", lambda: 0)
    monkeypatch.setattr(fa.gate, "locked", lambda: os.open(tmp_path / "lock", os.O_CREAT | os.O_RDWR))
    result = fa.Outcome()
    result.status = status
    monkeypatch.setattr(fa, "apply", lambda **kw: result)
    args = ["--destinations", str(tmp_path / "d.json"), "--expected-inventory", str(tmp_path / "e.json"), "--network-id", NET,
            "--backend-id", BACKEND, "--holder-id", HOLDER]
    assert fa.main(args) == code and status in fa.STATUSES


def test_main_refuses_non_root_short_ids_unreadable_inputs_and_a_busy_lock(tmp_path, monkeypatch):
    (tmp_path / "d.json").write_text("[]")
    (tmp_path / "e.json").write_text("{}")
    base = ["--destinations", str(tmp_path / "d.json"), "--expected-inventory", str(tmp_path / "e.json"), "--network-id", NET,
            "--backend-id", BACKEND, "--holder-id", HOLDER]
    monkeypatch.setattr(fa.os, "geteuid", lambda: 1000)
    assert fa.main(base) == 2
    monkeypatch.setattr(fa.os, "geteuid", lambda: 0)
    assert fa.main(base[:4] + ["--network-id", "abc"] + base[6:]) == 2
    assert fa.main(["--destinations", str(tmp_path / "nope.json")] + base[2:]) == 2
    monkeypatch.setattr(fa.gate, "locked", lambda: (_ for _ in ()).throw(fa.gate.GateBusy()))
    assert fa.main(base) == 2


def test_the_real_nft_lab_is_wired_into_ci_and_isolated():
    root = pathlib.Path(__file__).resolve().parents[2]
    ci = (root / ".github/workflows/ci.yml").read_text()
    assert "unshare --net --mount --propagation private python3 deploy/contabo/firewall_apply_lab.py" in ci
    lab = (root / "deploy/contabo/firewall_apply_lab.py").read_text()
    assert "isolated outer network namespace required" in lab
    for needle in ("applied twice", "expected_fingerprints", "_restore", "baseline", "rejected by the syntax check"):
        assert needle in lab
    assert "docker" not in re.sub(r'"[^"\n]*"', '""', lab.split('"""', 2)[2]).lower().replace("docker, no", "")


def test_a_plan_that_changes_between_the_first_check_and_the_moment_of_applying_refuses(env, monkeypatch):
    real = fa.collect_actual
    calls = {"n": 0}

    def shifting(*a, **k):
        actual, pid, iface = real(*a, **k)
        calls["n"] += 1
        return actual, pid, ("eth1" if calls["n"] == 1 else "eth2")     # the holder interface differs on the second pass
    monkeypatch.setattr(fa, "collect_actual", shifting)
    o = run(env)
    assert calls["n"] == 2 and o.status == "refused" and "plan changed" in text(o) and _no_load(env)


def test_the_host_file_defines_each_table_exactly_once_so_a_replace_never_stacks_rules(env):
    actual, pid, iface = fa.collect_actual(env.system, NET, BACKEND, HOLDER)
    host, ns = fa.build_texts(RECORDS, endpoints(), actual, iface)
    assert host.count("table inet olbos_ibkr_guard {") == 1 and host.count("table bridge olbos_ibkr_l2 {") == 1
    assert host.count("delete table bridge olbos_ibkr_l2") == 1 and host.count("delete table inet olbos_ibkr_guard") == 1
    assert ns.count("table inet olbos_ibkr_namespace {") == 1 and "table bridge" not in ns


@pytest.mark.parametrize("mutate", [
    lambda s: s.egress["Containers"].update({"d"*64: {}}),
    lambda s: s.egress["IPAM"]["Config"][0].update(Subnet="10.45.0.0/24"),
    lambda s: s.egress["Containers"][HOLDER].update(EndpointID="2"*64),
    lambda s: s.egress["Options"].update({"com.docker.network.bridge.enable_icc":"true"}),
    lambda s: s.cs[HOLDER]["NetworkSettings"]["Networks"].update(extra={}),
    lambda s: s.cs[HOLDER]["NetworkSettings"]["Networks"][fa.ibkr_egress.EGRESS].update(IPAddress="10.46.0.5"),
])
def test_real_apply_plan_refuses_bad_egress_evidence_before_loading(env, mutate):
    mutate(env.system)
    o = run(env)
    assert o.status == "refused" and _no_load(env)


def test_egress_identity_change_invalidates_existing_activation(env):
    ep = env.system.egress["Containers"][HOLDER]
    ep["EndpointID"] = "8"*64
    env.system.cs[HOLDER]["NetworkSettings"]["Networks"][fa.ibkr_egress.EGRESS]["EndpointID"] = ep["EndpointID"]
    o = run(env)
    assert o.status == "refused" and "activation does not bind" in text(o) and _no_load(env)
