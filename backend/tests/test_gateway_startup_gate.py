"""G4 startup safeguards (deploy/contabo/gateway_startup_gate.py): the bypass audit and the fail-closed manual-start gate.

In-process tests drive both with scripted command results; the isolated runtime tests execute the REAL script as a subprocess with
fake `docker`, `nft`, `systemctl` and `crontab` programs first on PATH and temp directories for /etc, so the exact-template
allowlist, the fixed environment and the exit codes are exercised for real. Nothing here touches a real Docker daemon, nft ruleset,
systemd or cron.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import pathlib
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "deploy" / "contabo" / "gateway_startup_gate.py"
sys.path.insert(0, str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location("gateway_startup_gate", SCRIPT)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
import quarantine_apply as qa  # noqa: E402 - the real receipt snapshot builds the test receipts

UID = os.getuid()
CID_GW, CID_HOLD, CID_OTHER = "a" * 12, "b" * 12, "c" * 12
HOLD_FULL = "b" * 64
EP, CMD = ["/bin/sh", "-ec"], ["echo locked"]
HOSTCFG = {"NetworkMode": f"container:{HOLD_FULL}", "Privileged": False, "CapAdd": None, "CapDrop": ["NET_ADMIN", "NET_RAW"], "PortBindings": {},
           "PidMode": "", "IpcMode": "private", "UsernsMode": "", "SecurityOpt": ["no-new-privileges:true"], "Devices": [], "Binds": None,
           "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}}
HOLD_HOSTCFG = {"NetworkMode": "none", "Privileged": False, "CapAdd": None, "CapDrop": ["ALL"], "PortBindings": {}, "PidMode": "", "IpcMode": "private",
                "UsernsMode": "", "SecurityOpt": ["no-new-privileges:true"], "Devices": [], "Binds": None, "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}}
CFG = {"Image": PIN if False else "image", "Env": GOOD_ENV if False else ["A=1"], "Entrypoint": EP, "Cmd": CMD, "User": "", "ExposedPorts": None, "Volumes": None,
       "WorkingDir": "", "Healthcheck": None}
MOUNTS = [{"Type": "volume", "Name": "gateway_settings", "Source": "/var/lib/docker/volumes/gateway_settings/_data", "Destination": "/home/ibgateway/Jts"}]
PIN = g.compose_pin()
DIGEST = PIN.split("@", 1)[1]
NS_DOC = {"nftables": [{"metainfo": {"v": 1}}, {"table": {"family": "inet", "name": "olbos_ibkr_namespace", "handle": 5}},
                       {"rule": {"family": "inet", "table": "olbos_ibkr_namespace", "chain": "c", "handle": 6, "expr": [{"drop": None}]}}]}
NFT_DOC = {"nftables": [{"metainfo": {"v": 1}}, {"table": {"family": "inet", "name": "olbos_ibkr_guard", "handle": 1}},
                        {"rule": {"family": "inet", "table": "olbos_ibkr_guard", "chain": "c", "handle": 2, "expr": [{"drop": None}]}}]}
GOOD_ENV = [f"{k}={v}" for k, v in g.REQUIRED_ENV.items()] + ["TWS_USERID=x"]


def out(stdout="", rc=0, stderr=""):
    return SimpleNamespace(stdout=stdout, returncode=rc, stderr=stderr)


CID_BACK = "e" * 64
GW_ID = "a" * 64
BROKER_ID, EGRESS_ID = "1" * 64, "2" * 64
BROKER_NET, EGRESS_NET = "olbostrade_contabo_broker_private", "olbostrade_contabo_ibkr_egress"


def path_readlink(path):
    for marker, value in (("/4242/", "net:[4026532001]"), ("/5555/", "net:[4026532001]"), ("/4243/", "net:[4026532002]")):
        if marker in path:
            return value
    return "net:[4026531840]"
OWNED = ("-N OLBOS_IBKR_BRIDGE\n-A OLBOS_IBKR_BRIDGE -s 10.0.0.2/32 -j ACCEPT\n"
         "-A OLBOS_IBKR_BRIDGE -s 10.0.0.3/32 -j ACCEPT\n-A OLBOS_IBKR_BRIDGE -j DROP\n")
BASELINE = ("-P INPUT ACCEPT\n-P FORWARD DROP\n-P OUTPUT ACCEPT\n-N DOCKER-USER\n-N DOCKER-FORWARD\n"
            "-A FORWARD -j DOCKER-USER\n-A FORWARD -j DOCKER-FORWARD\n-A DOCKER-USER -i unrelated -j RETURN\n")


def installed_filter():
    lines = BASELINE.splitlines()
    lines.insert(lines.index("-N DOCKER-FORWARD") + 1, "-N OLBOS_IBKR_BRIDGE")
    at = lines.index("-A DOCKER-USER -i unrelated -j RETURN")
    lines.insert(at, "-A DOCKER-USER -i olbosibkr0 -o olbosibkr0 -j OLBOS_IBKR_BRIDGE")
    return "\n".join(lines + OWNED.splitlines()[1:]) + "\n"


class World:
    """A scripted host. Override any entry to inject a defect; every command must match the allowlist or the test fails."""
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.containers = {CID_GW: "ibkr-gateway", CID_HOLD: "ibkr-namespace-holder", CID_OTHER: "caddy"}
        self.volume = json.dumps(["local", None, MOUNTS[0]["Source"]])
        self.inspect = {
            (CID_OTHER, "{{json .Mounts}}"): "[]",
            (CID_GW, "{{.Id}}"): "a" * 64,
            (CID_GW, "{{json .HostConfig.RestartPolicy}}"): json.dumps({"Name": "no", "MaximumRetryCount": 0}),
            (CID_GW, "{{json .Config.Labels}}"): json.dumps({"com.docker.compose.project": "ibkr"}),
            (CID_GW, "{{.State.Status}}"): "created", (CID_GW, "{{.Config.Image}}"): PIN, (CID_GW, "{{json .Config.Env}}"): json.dumps(GOOD_ENV),
            (CID_GW, "{{.HostConfig.NetworkMode}}"): f"container:{HOLD_FULL}", (CID_GW, "{{.HostConfig.Privileged}}"): "false",
            (CID_GW, "{{json .HostConfig.CapAdd}}"): "null", (CID_GW, "{{json .HostConfig.CapDrop}}"): json.dumps(["NET_ADMIN", "NET_RAW"]),
            (CID_GW, "{{json .HostConfig.PortBindings}}"): "{}", (CID_GW, "{{json .Config.Entrypoint}}"): json.dumps(EP),
            (CID_GW, "{{json .Config.Cmd}}"): json.dumps(CMD),
            (CID_GW, "{{json .HostConfig}}"): json.dumps(HOSTCFG), (CID_GW, "{{json .Config}}"): json.dumps(CFG), (CID_GW, "{{json .Mounts}}"): json.dumps(MOUNTS),
            (CID_HOLD, "{{json .HostConfig}}"): json.dumps(HOLD_HOSTCFG), (CID_HOLD, "{{json .Config}}"): json.dumps(dict(CFG, Cmd=["sleep", "infinity"])),
            (CID_HOLD, "{{json .Mounts}}"): "[]",
            (CID_HOLD, "{{.Config.Image}}"): "alpine:3.20", (CID_HOLD, "{{.Id}}"): HOLD_FULL, (CID_HOLD, "{{.State.Pid}}"): "4242",
            (CID_OTHER, "{{.Config.Image}}"): "caddy:2", (CID_OTHER, "{{json .Config.Labels}}"): "{}",
            (CID_OTHER, "{{json .Mounts}}"): "[]", (CID_OTHER, "{{json .HostConfig}}"): json.dumps({"Privileged": False, "PidMode": "", "CapAdd": None}),
            (CID_HOLD, "{{json .HostConfig.RestartPolicy}}"): json.dumps({"Name": "no", "MaximumRetryCount": 0}),
            (CID_HOLD, "{{json .Config.Labels}}"): json.dumps({}), (CID_HOLD, "{{.State.Running}} {{.State.Health.Status}}"): "true healthy",
        }
        self.units, self.crontab, self.timers, self.nft = "ssh.service enabled\nops46-lab.service disabled\n", out("0 3 * * * /x/backup.sh\n"), "", NFT_DOC
        self.ns_nft = NS_DOC
        self.atq = out("")
        self.docker_ps_fails = self.nft_fails = self.ns_fails = False
        self.filter = installed_filter()
        self._private_path()
        self.calls = []

    def _private_path(self):
        """Holder and backend with their interfaces, the never-started gateway and both reviewed networks."""
        ends = {HOLD_FULL: dict(pid=4242, endpoint="3" * 64, mac="02:00:00:00:00:02", ip="10.250.240.10", veth="vethhold"),
                CID_BACK: dict(pid=4243, endpoint="4" * 64, mac="02:00:00:00:00:01", ip="10.250.240.20", veth="vethback")}
        egress = dict(EndpointID="5" * 64, MacAddress="02:00:00:00:00:03", IPv4Address="10.250.241.10/24")
        self.records, self.links, self.peers = {}, [], {}
        for index, (cid, e) in enumerate(ends.items()):
            attached = {BROKER_NET: dict(NetworkID=BROKER_ID, EndpointID=e["endpoint"], MacAddress=e["mac"], IPAddress=e["ip"])}
            if cid == HOLD_FULL:
                attached[EGRESS_NET] = dict(NetworkID=EGRESS_ID, EndpointID=egress["EndpointID"],
                                            MacAddress=egress["MacAddress"], IPAddress="10.250.241.10")
            self.records[cid[:12]] = dict(
                Id=cid, State=dict(Running=True, Status="running", Pid=e["pid"], StartedAt="2026-12-21T01:00:00Z"),
                HostConfig=dict(RestartPolicy=dict(Name="no")),
                Config=dict(Env=["BROKER_WRITES_ENABLED=false", "EXECUTION_ENABLED=false"]),
                NetworkSettings=dict(Networks=attached))
            self.links.append(dict(ifindex=20 + index, link_index=30 + index, master="olbosibkr0", ifname=e["veth"],
                                   linkinfo=dict(info_kind="veth")))
            self.peers[str(e["pid"])] = [dict(ifindex=30 + index, link_index=20 + index, ifname="eth0", address=e["mac"],
                                              addr_info=[dict(family="inet", local=e["ip"])])]
        self.records[GW_ID[:12]] = dict(
            Id=GW_ID, State=dict(Running=False, Status="created", Pid=0, StartedAt="0001-01-01T00:00:00Z"),
            HostConfig=dict(RestartPolicy=dict(Name="no"), NetworkMode="container:" + HOLD_FULL))

        def network(name, ident, subnet, members, internal, bridge):
            return dict(Name=name, Id=ident, Driver="bridge", Scope="local", Internal=internal, EnableIPv6=False,
                        Options={"com.docker.network.bridge.name": bridge, "com.docker.network.bridge.enable_icc": "false"},
                        IPAM={"Config": [{"Subnet": subnet}]}, Containers=members)
        self.networks = {
            BROKER_NET: network(BROKER_NET, BROKER_ID, "10.250.240.0/24", {
                cid: dict(EndpointID=e["endpoint"], MacAddress=e["mac"], IPv4Address=e["ip"] + "/24")
                for cid, e in ends.items()}, True, "olbosibkr0"),
            EGRESS_NET: network(EGRESS_NET, EGRESS_ID, "10.250.241.0/24", {HOLD_FULL: egress}, False, "olbosibkr1")}

    def __call__(self, argv):
        assert g.allowed(argv), argv
        self.calls.append(argv)
        if argv[0] == "docker":
            rest = argv[3:]
            if rest[0] == "network":
                net = self.networks.get(rest[2]) or next((n for n in self.networks.values() if n and n["Id"] == rest[2]), None)
                return out(json.dumps([net])) if net else out(rc=1)
            if rest[:3] == ["inspect", "--type", "container"]:
                record = self.records.get(rest[3][:12])
                return out(json.dumps([record])) if record else out(rc=1)
            if rest[0] == "volume":
                return out(self.volume)
            if rest[0] == "ps":
                return out(rc=1) if self.docker_ps_fails else out("".join(f"{c} {n}\n" for c, n in self.containers.items()))
            key = (rest[3], rest[2])
            return out(self.inspect[key]) if key in self.inspect else out(rc=1)
        if argv == ["ip", "-j", "-d", "link", "show"]:
            return out(json.dumps(self.links))
        if argv[0] == "nsenter" and "addr" in argv:
            return out(json.dumps(self.peers.get(argv[2], [])))
        if argv == ["iptables", "-S"]:
            return out(self.filter) if self.filter is not None else out(rc=1)
        if argv == ["atq"]:
            return self.atq
        if argv[0] == "nsenter":
            return out(rc=1) if self.ns_fails else out(json.dumps(self.ns_nft))
        if argv[0] == "nft":
            return out(rc=1) if self.nft_fails else out(json.dumps(self.nft))
        if argv[0] == "systemctl":
            return out(self.units if argv[1] == "list-unit-files" else self.timers)
        return self.crontab


def mk(tmp_path, content="", mode=0o644):
    p = tmp_path / "f"
    p.write_text(content)
    os.chmod(p, mode)
    return str(p)


def _rewrite(path, text):
    if os.path.exists(path):
        os.chmod(path, 0o600)
    pathlib.Path(path).write_text(text)
    os.chmod(path, 0o600)


def receipt(world, host, ns):
    """A complete receipt, produced by the same snapshot the release tool and the gate compare against."""
    digest = g.gateway_path_checks.layout.verify_installed(BASELINE, installed_filter(), OWNED)
    snap = qa.endpoint_snapshot(world, {"holder_id": HOLD_FULL, "backend_id": CID_BACK, "gateway_id": GW_ID}, host, ns, digest,
                                readlink=path_readlink)
    return json.dumps(snap, sort_keys=True, separators=(",", ":"))


def files(tmp_path, world, *, approved=True, approval=True):
    d = tmp_path
    marker = d / "etc" / "gateway-manual-start"
    marker.parent.mkdir(exist_ok=True)
    os.chmod(marker.parent, 0o755)
    marker.write_text("")
    os.chmod(marker, 0o644)
    host = g.installed_policy_fingerprint(world)
    ns = g.namespace_policy_fingerprint(world, "4242")
    pol = d / "policy"
    pol.write_text(f"host={host}\nnamespace={ns}\n")
    os.chmod(pol, 0o644)
    appr = d / "approval"
    gcfg = g.config_digest(HOSTCFG, CFG, [{"mount": MOUNTS[0], "volume": ["local", None, MOUNTS[0]["Source"]]}])
    hcfg = g.config_digest(HOLD_HOSTCFG, dict(CFG, Cmd=["sleep", "infinity"]), [])
    appr.write_text(g.approval_value(host, ns, DIGEST, g.command_digest(EP, CMD), gcfg, hcfg))
    os.chmod(appr, 0o644)
    paths = {}
    for name, content in (("filter_baseline", BASELINE), ("filter_owned", OWNED)):
        paths[name] = str(d / "etc" / name)
        _rewrite(paths[name], content)
    paths["endpoint_binding"] = str(d / "etc" / "endpoint_binding")
    _rewrite(paths["endpoint_binding"], receipt(world, host, ns))
    return {"marker": str(marker), "approved_policy": str(pol if approved else d / "nopolicy"),
            "start_approval": str(appr if approval else d / "noapproval"), "cron_dirs": (), "crontab_file": str(d / "no-crontab"),
            "boot_paths": (), "linger_dir": str(d / "no-linger"), "context_dirs": (),
            "docker_daemon_json": str(d / "no-daemon.json"), "docker_unit_paths": (), "path_readlink": path_readlink, **paths}


def labels(res):
    return res.results


def run_audit(w, marker, **kw):
    return g.audit(w, marker, owner_uid=UID, cron_dirs=kw.get("cron_dirs", ()), crontab_file=kw.get("crontab_file", str(pathlib.Path(marker).parent / "none")),
                   boot_paths=kw.get("boot_paths", ()), linger_dir=kw.get("linger_dir", str(pathlib.Path(marker).parent / "no-linger")),
                   context_dirs=kw.get("context_dirs", ()), docker_daemon_json=kw.get("docker_daemon_json", str(pathlib.Path(marker).parent / "no-daemon.json")),
                   docker_unit_paths=kw.get("docker_unit_paths", ()), at_spool_dirs=kw.get("at_spool_dirs", ()))


def run_gate(w, f):
    return g.gate(w, **f, owner_uid=UID)


SIGN = "a start is authorisable in this change (isolation design wired, owner activation approval)"


# ── the exact-template allowlist ────────────────────────────────────────────

@pytest.mark.parametrize("argv", [
    g.DOCKER + ["ps", "-a", "--format", "{{.ID}} {{.Names}}"], g.DOCKER + ["inspect", "-f", "{{.State.Status}}", CID_GW],
    ["nft", "-j", "list", "table", "inet", "olbos_ibkr_guard"], ["crontab", "-l"],
    ["systemctl", "list-unit-files", "--no-legend", "--no-pager"], ["systemctl", "list-timers", "--all", "--no-legend", "--no-pager"],
])
def test_the_commands_it_uses_are_allowed(argv):
    assert g.allowed(argv)


@pytest.mark.parametrize("argv", [
    g.DOCKER + ["start", "ibkr-gateway"], g.DOCKER + ["run", "x"], g.DOCKER + ["stop", CID_GW], g.DOCKER + ["rm", "-f", CID_GW],
    g.DOCKER + ["update", "--restart=no", CID_GW], g.DOCKER + ["exec", CID_GW, "sh"], g.DOCKER + ["inspect", "-f", "{{.State.Status}}", "x; rm"],
    g.DOCKER + ["inspect", "-f", "{{json .NetworkSettings}}", CID_GW], g.DOCKER + ["inspect", "-f", "{{.State.Status}}", "NOTHEX"],
    ["docker", "ps", "-a", "--format", "{{.ID}} {{.Names}}"], ["docker", "--host", "tcp://x:2375", "ps"],
    ["nft", "add", "rule", "x"], ["nft", "flush", "ruleset"], ["nft", "-j", "list", "table", "inet", "other"], ["nft", "-j", "list", "ruleset"],
    ["systemctl", "enable", "x"], ["systemctl", "start", "x"], ["crontab", "-r"], ["crontab", "-e"], ["rm", "-rf", "/"], [],
])
def test_nothing_that_changes_state_can_run(argv):
    assert not g.allowed(argv)


def test_a_denied_command_raises_before_it_runs(monkeypatch):
    monkeypatch.setattr(g.subprocess, "run", lambda *a, **k: pytest.fail("executed"))
    with pytest.raises(PermissionError):
        g.run(g.DOCKER + ["start", "ibkr-gateway"])


def test_a_timeout_is_a_failed_read_with_a_fixed_environment(monkeypatch):
    seen = {}

    def boom(argv, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(argv, 30)
    monkeypatch.setattr(g.subprocess, "run", boom)
    r = g.run(["crontab", "-l"])
    assert r.returncode == 124 and r.stdout == "" and seen["env"] == g.SAFE_ENV and seen["timeout"] == 30


# ── audit ───────────────────────────────────────────────────────────────────

def test_a_clean_marked_host_passes_the_audit(tmp_path):
    w = World(tmp_path)
    res = run_audit(w, files(tmp_path, w)["marker"])
    assert not res.failed, res.lines


def test_no_gateway_container_at_all_is_a_pass(tmp_path):
    w = World(tmp_path)
    w.containers = {CID_OTHER: "caddy"}
    assert not run_audit(w, files(tmp_path, w)["marker"]).failed


@pytest.mark.parametrize("policy", [{"Name": "always", "MaximumRetryCount": 0}, {"Name": "unless-stopped", "MaximumRetryCount": 0},
                                    {"Name": "on-failure", "MaximumRetryCount": 3}, {"Name": "no", "MaximumRetryCount": 2}, {}, None])
def test_any_restart_policy_but_exactly_no_fails(tmp_path, policy):
    w = World(tmp_path)
    w.inspect[(CID_GW, "{{json .HostConfig.RestartPolicy}}")] = json.dumps(policy)
    res = run_audit(w, files(tmp_path, w)["marker"])
    assert res.failed and not labels(res)["container #1 restart policy is exactly 'no'"]


def test_a_coolify_owned_gateway_container_fails(tmp_path):
    w = World(tmp_path)
    w.inspect[(CID_GW, "{{json .Config.Labels}}")] = json.dumps({"coolify.managed": "true"})
    assert not labels(run_audit(w, files(tmp_path, w)["marker"]))["container #1 is not owned by Coolify"]


MARKER_LABEL = "manual-start marker is a regular file (not a symlink), root-owned, not group/other writable"
PARENT_LABEL = "marker's parent directory is a real directory, root-owned, not group/other writable"


def test_every_defect_in_the_inventory_fails_the_audit(tmp_path):
    for mutate, label in [
        (lambda w: setattr(w, "units", "ops46-lab.service enabled\n"), "no ops46/ibkr/gateway systemd unit is enabled"),
        (lambda w: setattr(w, "units", "ibkr-gateway.service enabled-runtime\n"), "no ops46/ibkr/gateway systemd unit is enabled"),
        (lambda w: setattr(w, "crontab", out("@reboot docker start ibkr-gateway\n")), "no gateway/ibkr/@reboot entry in the invoking user's crontab"),
        (lambda w: setattr(w, "crontab", out("*/5 * * * * /opt/olbostrade/deploy/hetzner/ibkr_watchdog.sh\n")),
         "no gateway/ibkr/@reboot entry in the invoking user's crontab"),
        (lambda w: setattr(w, "timers", "x ibkr-start.timer y\n"), "no gateway/ibkr systemd timer"),
    ]:
        w = World(tmp_path)
        mutate(w)
        assert not labels(run_audit(w, files(tmp_path, w)["marker"]))[label], label


def test_a_commented_cron_line_is_not_an_entry_and_no_crontab_is_fine(tmp_path):
    w = World(tmp_path)
    w.crontab = out("#CUTOVER# */5 * * * * ibkr_watchdog.sh\n")
    assert not run_audit(w, files(tmp_path, w)["marker"]).failed
    w.crontab = out("", rc=1, stderr="no crontab for root")
    assert not run_audit(w, files(tmp_path, w)["marker"]).failed


@pytest.mark.parametrize("what", ["docker", "units", "crontab", "timers"])
def test_a_failed_read_is_a_fail_never_a_pass(tmp_path, what):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    if what == "docker":
        w.docker_ps_fails = True
    elif what == "crontab":
        w.crontab = out("", rc=2, stderr="boom")
    else:
        original = w.__call__
        which = "list-unit-files" if what == "units" else "list-timers"
        w.__class__ = type("W", (World,), {"__call__": lambda self, argv: out(rc=1) if argv[:2] == ["systemctl", which] else original(argv)})
    assert run_audit(w, marker).failed


def test_a_malformed_container_list_fails(tmp_path):
    w = World(tmp_path)
    w.containers = {"NOTANID": "x"}
    assert run_audit(w, files(tmp_path, w)["marker"]).failed


def test_the_audit_is_never_an_all_clear_it_lists_what_it_cannot_check(tmp_path):
    w = World(tmp_path)
    res = run_audit(w, files(tmp_path, w)["marker"])
    manual = [ln for ln in res.lines if ln.startswith("[MANUAL]")]
    assert not res.failed and len(manual) == len(g.MANUAL_CHECKS) >= 4
    assert any("renamed wrapper" in m for m in manual) and any("other users" in m for m in manual)


# ── identification, marker and cron coverage ────────────────────────────────

def test_a_gateway_renamed_to_something_innocent_is_still_found_by_its_image_or_label(tmp_path):
    for image, labels_json in [("ghcr.io/gnzsnz/ib-gateway@sha256:" + "1" * 64, "{}"), ("alpine", json.dumps({"app": "ibkr-bridge"}))]:
        w = World(tmp_path)
        w.containers = {CID_OTHER: "totally-innocent"}
        w.inspect[(CID_OTHER, "{{.Config.Image}}")] = image
        w.inspect[(CID_OTHER, "{{json .Config.Labels}}")] = labels_json
        w.inspect[(CID_OTHER, "{{json .HostConfig.RestartPolicy}}")] = json.dumps({"Name": "unless-stopped"})
        res = run_audit(w, files(tmp_path, w)["marker"])
        assert res.failed and not labels(res)["container #1 restart policy is exactly 'no'"], image


def test_an_innocent_container_with_no_gateway_trace_is_not_flagged(tmp_path):
    w = World(tmp_path)
    w.containers = {CID_OTHER: "caddy"}
    res = run_audit(w, files(tmp_path, w)["marker"])
    assert not res.failed and labels(res)["gateway-like containers (by name, image or label) found; none is also fine"]


def test_an_unreadable_image_or_labels_read_fails(tmp_path):
    w = World(tmp_path)
    del w.inspect[(CID_OTHER, "{{.Config.Image}}")]
    assert labels(run_audit(w, files(tmp_path, w)["marker"]))["container image and labels readable"] is False


@pytest.mark.parametrize("setup", ["missing", "world_writable", "directory", "symlink", "parent_world_writable", "parent_is_symlink"])
def test_a_missing_loose_or_symlinked_marker_or_parent_fails(tmp_path, setup):
    w = World(tmp_path)
    marker = pathlib.Path(files(tmp_path, w)["marker"])
    if setup == "missing":
        marker = tmp_path / "etc" / "nope"
    elif setup == "world_writable":
        os.chmod(marker, 0o666)
    elif setup == "directory":
        marker = tmp_path / "etc"
    elif setup == "symlink":
        link = tmp_path / "etc" / "link"
        link.symlink_to(marker)
        marker = link
    elif setup == "parent_world_writable":
        os.chmod(marker.parent, 0o777)
    else:
        real = tmp_path / "realetc"
        real.mkdir()
        (real / "gateway-manual-start").write_text("")
        os.chmod(real / "gateway-manual-start", 0o644)
        os.chmod(real, 0o755)
        (tmp_path / "linketc").symlink_to(real)
        marker = tmp_path / "linketc" / "gateway-manual-start"
    res = run_audit(w, str(marker))
    assert res.failed and not (labels(res)[MARKER_LABEL] and labels(res)[PARENT_LABEL])


def test_a_marker_owned_by_someone_else_fails(tmp_path):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    res = g.audit(w, marker, owner_uid=UID + 1, cron_dirs=(), crontab_file=str(tmp_path / "x"))
    assert not labels(res)[MARKER_LABEL] and not labels(res)[PARENT_LABEL]


def test_the_system_crontab_and_cron_and_spool_directories_are_scanned(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    d = tmp_path / "cron.d"
    d.mkdir()
    (d / "x").write_text("# fine\n@reboot root docker start ibkr-gateway\n")
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "alice").write_text("*/5 * * * * /opt/ibkr_watchdog.sh\n")
    etc_crontab = tmp_path / "crontab"
    etc_crontab.write_text("17 * * * * root run-parts /etc/cron.hourly\n@reboot root /usr/local/bin/gw-up\n")
    res = run_audit(w, f["marker"], cron_dirs=(str(d), str(spool)), crontab_file=str(etc_crontab))
    assert not labels(res)[f"no gateway/ibkr/@reboot entry in {d}"]
    assert not labels(res)[f"no gateway/ibkr/@reboot entry in {spool}"]
    assert not labels(res)[f"no gateway/ibkr/@reboot entry in {etc_crontab}"]


def test_a_commented_or_clean_cron_directory_passes_and_an_unreadable_entry_fails(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    d = tmp_path / "cron.d"
    d.mkdir()
    (d / "ok").write_text("# @reboot ibkr is only a comment\n0 3 * * * root /x/backup\n")
    assert labels(run_audit(w, f["marker"], cron_dirs=(str(d),)))[f"no gateway/ibkr/@reboot entry in {d}"]
    if os.geteuid() != 0:
        (d / "locked").write_text("x")
        os.chmod(d / "locked", 0)
        assert not labels(run_audit(w, f["marker"], cron_dirs=(str(d),)))[f"no gateway/ibkr/@reboot entry in {d}"]


# ── the gate: it reports, and in this change it always refuses ──────────────

def only_the_authorisation_fails(res):
    failing = [k for k, v in res.results.items() if not v]
    return failing == [SIGN]


def test_a_perfect_world_passes_every_check_but_the_gate_still_refuses_and_prints_no_start_command(tmp_path):
    w = World(tmp_path)
    res = run_gate(w, files(tmp_path, w))
    assert only_the_authorisation_fails(res), [k for k, v in res.results.items() if not v]
    assert res.failed
    text = "\n".join(res.lines)
    assert "docker start" not in text
    assert not any(a[:4] == g.DOCKER + ["start"] for a in w.calls)


def test_main_exits_one_and_prints_refused_even_for_a_perfect_world(tmp_path, monkeypatch, capsys):
    w = World(tmp_path)
    f = files(tmp_path, w)
    monkeypatch.setattr(g.os, "geteuid", lambda: 0)
    real_locked = g.locked
    monkeypatch.setattr(g, "locked", lambda path=None: real_locked(str(tmp_path / "lock")))      # the default /run path is root-only
    result = run_gate(w, f)
    seen = {}
    monkeypatch.setattr(g, "gate_stable", lambda **kw: seen.update(kw) or result)
    assert g.main(["gate"]) == 1
    assert set(seen) == {"management", "management_approved", "management_cron"}        # the exception is enabled: the approval is loaded and passed in
    printed = capsys.readouterr().out
    assert "GATE: REFUSED" in printed and "docker start" not in printed


def test_main_refuses_when_another_run_holds_the_lock(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(g.os, "geteuid", lambda: 0)
    lock = str(tmp_path / "lock")
    real_locked = g.locked
    first = real_locked(lock)
    try:
        monkeypatch.setattr(g, "locked", lambda path=lock: real_locked(lock))
        assert g.main(["gate"]) == 2 and "holds the lock" in capsys.readouterr().err
        with pytest.raises(g.GateBusy):
            real_locked(lock)
    finally:
        os.close(first)
    os.close(real_locked(lock))                                           # free again once released


def test_a_second_consecutive_gate_run_must_see_identical_ids_and_digests(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    assert not [k for k, v in g.gate_stable(w, **f, owner_uid=UID).results.items() if not v and k != SIGN]

    class Drifting(World):
        n = 0

        def __call__(self, argv):
            if argv[0] == "docker" and argv[3:5] == ["inspect", "-f"] and argv[5] == "{{.Id}}" and argv[6] == CID_HOLD:
                Drifting.n += 1
                return out(("b" if Drifting.n == 1 else "e") * 64)             # the holder was replaced between the two runs
            return super().__call__(argv)
    d = Drifting(tmp_path)
    res = g.gate_stable(d, **f, owner_uid=UID)
    assert not res.results["identities and digests are identical across two consecutive runs"]


def test_main_audit_says_it_is_not_an_all_clear(tmp_path, monkeypatch, capsys):
    w = World(tmp_path)
    f = files(tmp_path, w)
    monkeypatch.setattr(g.os, "geteuid", lambda: 0)
    real_locked = g.locked
    monkeypatch.setattr(g, "locked", lambda path=None: real_locked(str(tmp_path / "lock")))
    result = run_audit(w, f["marker"])
    monkeypatch.setattr(g, "audit", lambda **kw: result)
    assert g.main(["audit"]) == 0
    assert "NOT AN ALL-CLEAR" in capsys.readouterr().out


DRIFTS = [
    ("host policy drift", lambda w: setattr(w, "nft", {"nftables": NFT_DOC["nftables"] + [{"rule": {"table": "olbos_ibkr_guard", "expr": [{"accept": None}]}}]}),
     "installed host policy fingerprint equals the approved one"),
    ("host policy unreadable", lambda w: setattr(w, "nft_fails", True), "installed host nft policy readable"),
    ("namespace policy drift", lambda w: setattr(w, "ns_nft", {"nftables": NS_DOC["nftables"] + [{"rule": {"table": "olbos_ibkr_namespace", "expr": [{"accept": None}]}}]}),
     "namespace-local policy fingerprint equals the approved one"),
    ("namespace policy missing", lambda w: setattr(w, "ns_fails", True), "namespace-local nft policy readable inside the holder"),
    ("holder missing", lambda w: w.containers.pop(CID_HOLD), "exactly one idle namespace-holder container"),
    ("holder unhealthy", lambda w: w.inspect.__setitem__((CID_HOLD, "{{.State.Running}} {{.State.Health.Status}}"), "true unhealthy"),
     "namespace holder running and healthy"),
    ("holder restarts", lambda w: w.inspect.__setitem__((CID_HOLD, "{{json .HostConfig.RestartPolicy}}"), json.dumps({"Name": "always"})),
     "namespace holder restart policy is exactly 'no'"),
    ("holder pid unreadable", lambda w: w.inspect.__setitem__((CID_HOLD, "{{.State.Pid}}"), "abc"), "holder identity and process id readable"),
    ("gateway missing", lambda w: w.containers.pop(CID_GW), "exactly one gateway container, created and not running"),
    ("gateway already running", lambda w: w.inspect.__setitem__((CID_GW, "{{.State.Status}}"), "running"), "gateway container is 'created' (never started)"),
    ("image drift", lambda w: w.inspect.__setitem__((CID_GW, "{{.Config.Image}}"), "ghcr.io/gnzsnz/ib-gateway@sha256:" + "0" * 64),
     "gateway image equals the Compose digest pin"),
    ("tag not digest", lambda w: w.inspect.__setitem__((CID_GW, "{{.Config.Image}}"), "ghcr.io/gnzsnz/ib-gateway:latest"), "gateway image equals the Compose digest pin"),
    ("live trading", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Env}}"), json.dumps([e.replace("TRADING_MODE=paper", "TRADING_MODE=live") for e in GOOD_ENV])),
     "gateway environment is paper, read-only, secondary-session, no blind trading"),
    ("primary override", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Env}}"), json.dumps([e.replace("=secondary", "=primaryoverride") for e in GOOD_ENV])),
     "gateway environment is paper, read-only, secondary-session, no blind trading"),
    ("read-only off", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Env}}"), json.dumps([e for e in GOOD_ENV if not e.startswith("READ_ONLY_API")])),
     "gateway environment is paper, read-only, secondary-session, no blind trading"),
    ("restart always on the gateway", lambda w: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.RestartPolicy}}"), json.dumps({"Name": "always"})),
     "startup-bypass audit passes"),
    ("host network", lambda w: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "host"), "gateway joins exactly the holder's network namespace (container:<holder id>)"),
    ("bridge network (the current compose)", lambda w: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "ibkr_broker"),
     "gateway joins exactly the holder's network namespace (container:<holder id>)"),
    ("another container's namespace", lambda w: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "container:" + "d" * 64),
     "gateway joins exactly the holder's network namespace (container:<holder id>)"),
    ("privileged", lambda w: w.inspect.__setitem__((CID_GW, "{{.HostConfig.Privileged}}"), "true"), "gateway is not privileged"),
    ("NET_ADMIN added", lambda w: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.CapAdd}}"), json.dumps(["NET_ADMIN"])), "gateway has no added capabilities"),
    ("NET_RAW not dropped", lambda w: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.CapDrop}}"), json.dumps(["NET_ADMIN"])), "gateway drops NET_ADMIN and NET_RAW"),
    ("no caps dropped", lambda w: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.CapDrop}}"), "null"), "gateway drops NET_ADMIN and NET_RAW"),
    ("published port", lambda w: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.PortBindings}}"), json.dumps({"4004/tcp": [{"HostPort": "4004"}]})),
     "gateway publishes no ports"),
    ("different command", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Cmd}}"), json.dumps(["run.sh"])),
     "root-owned start approval binds the policies, image digest, command and both effective configurations"),
    ("different entrypoint", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Entrypoint}}"), json.dumps(["/home/ibgateway/scripts/run.sh"])),
     "root-owned start approval binds the policies, image digest, command and both effective configurations"),
]


@pytest.mark.parametrize("name,mutate,label", DRIFTS, ids=[d[0] for d in DRIFTS])
def test_every_drift_is_reported_and_refuses(tmp_path, name, mutate, label):
    w = World(tmp_path)
    f = files(tmp_path, w)                           # approvals were minted for the GOOD state
    mutate(w)
    res = run_gate(w, f)
    assert res.failed and not labels(res)[label], (name, res.lines)


def test_a_missing_marker_policy_file_or_approval_each_refuse(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    assert run_gate(w, dict(f, marker=str(tmp_path / "etc" / "nomarker"))).failed
    assert not labels(run_gate(w, dict(f, approved_policy=str(tmp_path / "x"))))["approved policy fingerprint file present (root-owned, host= and namespace= lines)"]
    assert not labels(run_gate(w, dict(f, start_approval=str(tmp_path / "x"))))["root-owned start approval binds the policies, image digest, command and both effective configurations"]


def test_a_malformed_policy_file_is_no_approval(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    for text in ["", "host=abc\nnamespace=def\n", "host=" + "a" * 64 + "\n", "x=" + "a" * 64 + "\nnamespace=" + "b" * 64, "a" * 64]:
        pathlib.Path(f["approved_policy"]).write_text(text)
        assert not labels(run_gate(w, f))["approved policy fingerprint file present (root-owned, host= and namespace= lines)"], text


def test_an_approval_minted_for_another_image_or_policy_does_not_match(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    cmd = g.command_digest(EP, CMD)
    host, ns = g.installed_policy_fingerprint(w), g.namespace_policy_fingerprint(w, "4242")
    gcfg, hcfg = g.config_digest(HOSTCFG, CFG, [{"mount": MOUNTS[0], "volume": ["local", None, MOUNTS[0]["Source"]]}]), g.config_digest(HOLD_HOSTCFG, dict(CFG, Cmd=["sleep", "infinity"]), [])
    for wrong in (g.approval_value("0" * 64, ns, DIGEST, cmd, gcfg, hcfg), g.approval_value(host, "0" * 64, DIGEST, cmd, gcfg, hcfg),
                  g.approval_value(host, ns, "sha256:" + "1" * 64, cmd, gcfg, hcfg), g.approval_value(host, ns, DIGEST, "2" * 64, gcfg, hcfg),
                  g.approval_value(host, ns, DIGEST, cmd, "3" * 64, hcfg), g.approval_value(host, ns, DIGEST, cmd, gcfg, "4" * 64), "junk"):
        pathlib.Path(f["start_approval"]).write_text(wrong)
        assert not labels(run_gate(w, f))["root-owned start approval binds the policies, image digest, command and both effective configurations"]


def test_a_group_writable_or_symlinked_approval_is_not_trusted(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    key = "root-owned start approval binds the policies, image digest, command and both effective configurations"
    assert labels(run_gate(w, f))[key] is True
    os.chmod(f["start_approval"], 0o664)
    assert not labels(run_gate(w, f))[key]
    os.chmod(f["start_approval"], 0o644)
    link = tmp_path / "link"
    link.symlink_to(f["start_approval"])
    assert not labels(run_gate(w, dict(f, start_approval=str(link))))[key]


def test_the_compose_pin_is_a_digest_and_the_container_is_locked_by_default():
    text = (REPO / "docker-compose.coolify.ibkr.yml").read_text()
    assert PIN and "@sha256:" in PIN and 'restart: "no"' in text


def test_the_current_pinned_compose_does_not_share_the_holders_namespace_which_is_why_the_gate_must_refuse():
    text = (REPO / "docker-compose.coolify.ibkr.yml").read_text()
    assert "network_mode" not in text and "gateway_egress" in text           # the isolation design is not wired yet


def test_output_contains_only_fixed_labels_no_ids_or_env_values(tmp_path):
    w = World(tmp_path)
    w.inspect[(CID_GW, "{{json .Config.Env}}")] = json.dumps(GOOD_ENV + ["TWS_PASSWORD=sk-super-secret"])
    text = "\n".join(run_gate(w, files(tmp_path, w)).lines)
    for secret in ("sk-super-secret", CID_GW, CID_HOLD, HOLD_FULL, "TWS_USERID"):
        assert secret not in text


def test_the_module_contains_no_way_to_start_or_change_anything():
    import ast
    src = SCRIPT.read_text()
    tree = ast.parse(src)
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert not {s for s in strings if s in ("start", "run", "create", "restart", "update", "stop", "rm", "kill", "exec", "enable", "add", "flush")}
    assert 'add_argument("--execute"' not in src and "args.execute" not in src


@pytest.mark.parametrize("argv", [
    ["nsenter", "-t", "4242", "-n", "nft", "-j", "list", "table", "inet", "olbos_ibkr_namespace"],
])
def test_the_namespace_read_is_allowed_and_variants_are_not(argv):
    assert g.allowed(argv)
    for bad in (argv[:2] + ["0"] + argv[3:], argv[:2] + ["x"] + argv[3:], argv[:3] + ["-m"] + argv[4:], argv[:9] + ["other"],
                argv + ["extra"], argv[:4] + ["sh"], ["nsenter", "-t", "4242", "-n", "ss", "-K"]):
        assert not g.allowed(bad), bad


SECOND = "root-owned start approval binds the policies, image digest, command and both effective configurations"


def _gw(mutate):
    def go(w):
        cfg = json.loads(w.inspect[(CID_GW, "{{json .HostConfig}}")])
        mutate(cfg)
        w.inspect[(CID_GW, "{{json .HostConfig}}")] = json.dumps(cfg)
    return go


ISOLATION = [
    ("seccomp", {"SecurityOpt": ["no-new-privileges:true", "seccomp=unconfined"]}),
    ("apparmor", {"SecurityOpt": ["no-new-privileges:true", "apparmor=unconfined"]}),
    ("label", {"SecurityOpt": ["no-new-privileges:true", "label=disable"]}),
    ("misleading option", {"SecurityOpt": ["label=no-new-privileges"]}),
    ("conflicting options", {"SecurityOpt": ["no-new-privileges:true", "no-new-privileges:false"]}),
    ("bad options type", {"SecurityOpt": 1}),
    ("double slash socket", {"Binds": ["//run/docker.sock:/s"]}),
    ("pid host", {"PidMode": "host"}), ("ipc host", {"IpcMode": "host"}), ("ipc another container", {"IpcMode": "container:" + "d" * 64}),
    ("userns host", {"UsernsMode": "host"}), ("no-new-privileges missing", {"SecurityOpt": []}), ("no-new-privileges false", {"SecurityOpt": ["no-new-privileges:false"]}),
    ("device attached", {"Devices": [{"PathOnHost": "/dev/net/tun"}]}), ("privileged in HostConfig", {"Privileged": True}),
    ("docker socket bind", {"Binds": ["/var/run/docker.sock:/var/run/docker.sock"]}), ("host root bind", {"Binds": ["/:/host:ro"]}),
    ("etc bind", {"Binds": ["/etc:/hostetc"]}),
]


@pytest.mark.parametrize("name,change", ISOLATION, ids=[i[0] for i in ISOLATION])
def test_container_configuration_that_could_defeat_the_isolation_is_reported_and_refuses(tmp_path, name, change):
    w = World(tmp_path)
    f = files(tmp_path, w)
    _gw(lambda cfg: cfg.update(change))(w)
    res = run_gate(w, f)
    assert not labels(res)["gateway effective configuration cannot defeat the isolation"], name
    assert not labels(res)[SECOND]                                     # and it no longer matches the approved configuration either


def test_a_mounted_docker_socket_or_dangerous_source_is_found_in_resolved_mounts_too(tmp_path):
    for bad in ({"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"},
                {"Type": "bind", "Source": "/", "Destination": "/host"}, {"Type": "bind", "Source": "/srv/x", "Destination": "/run/docker.sock"}):
        w = World(tmp_path)
        f = files(tmp_path, w)
        w.inspect[(CID_GW, "{{json .Mounts}}")] = json.dumps(MOUNTS + [bad])
        assert not labels(run_gate(w, f))["gateway effective configuration cannot defeat the isolation"], bad


def test_any_change_to_the_gateways_effective_configuration_breaks_the_approval(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    assert labels(run_gate(w, f))[SECOND] is True
    _gw(lambda cfg: cfg.update(ExtraHosts=["x:1.2.3.4"]))(w)                    # a field no individual check looks at
    assert labels(run_gate(w, f))[SECOND] is False


def test_the_holders_effective_configuration_is_verified_and_bound_too(tmp_path):
    for mutate in (lambda c: c.update(Privileged=True), lambda c: c.update(Binds=["/var/run/docker.sock:/s"]), lambda c: c.update(PidMode="host"),
                   lambda c: c.update(SecurityOpt=[])):
        w = World(tmp_path)
        f = files(tmp_path, w)
        cfg = json.loads(w.inspect[(CID_HOLD, "{{json .HostConfig}}")])
        mutate(cfg)
        w.inspect[(CID_HOLD, "{{json .HostConfig}}")] = json.dumps(cfg)
        res = run_gate(w, f)
        assert not labels(res)["holder effective configuration cannot defeat the isolation"] and not labels(res)[SECOND]
    w = World(tmp_path)
    f = files(tmp_path, w)
    w.inspect[(CID_HOLD, "{{json .Config}}")] = json.dumps(dict(CFG, Cmd=["sleep", "60"], Image="evil"))      # the holder's command or image changed
    assert not labels(run_gate(w, f))[SECOND]


@pytest.mark.parametrize("key", ["{{json .HostConfig}}", "{{json .Config}}", "{{json .Mounts}}"])
def test_an_unreadable_effective_configuration_fails_closed(tmp_path, key):
    w = World(tmp_path)
    f = files(tmp_path, w)
    del w.inspect[(CID_GW, key)]
    res = run_gate(w, f)
    assert not labels(res)["gateway effective configuration readable"] and not labels(res)[SECOND]


def test_config_digest_rejects_wrong_shapes():
    assert g.config_digest(None, {}, []) is None and g.config_digest({}, [], []) is None and g.config_digest({}, {}, {}) is None
    assert g.config_digest({}, {}, []) is not None


def test_config_digest_survives_docker_dropping_the_default_oom_setting_at_start():
    """24 Dec 2026: on cgroup v2 the start itself turned OomKillDisable from false to null, and the start tool stopped the Gateway."""
    created = dict(HOSTCFG, OomKillDisable=False)
    assert g.config_digest(created, CFG, []) == g.config_digest(dict(HOSTCFG, OomKillDisable=None), CFG, [])
    assert created["OomKillDisable"] is False                                      # the caller's data is not modified
    for other in (True, 0, ""):
        assert g.config_digest(dict(HOSTCFG, OomKillDisable=other), CFG, []) != g.config_digest(created, CFG, [])
    assert g.config_digest(dict(created, Privileged=True), CFG, []) != g.config_digest(created, CFG, [])


@pytest.mark.parametrize("key", ["Dns", "DnsOptions", "DnsSearch"])
def test_config_digest_survives_a_docker_restart_rewriting_an_empty_dns_setting(key):
    """29 Dec 2026: after a reboot Docker reported [] instead of null, so the approval of unchanged containers no longer matched."""
    before = {**HOSTCFG, key: None}
    assert g.config_digest(before, CFG, []) == g.config_digest({**HOSTCFG, key: []}, CFG, []) and before[key] is None
    for other in (["8.8.8.8"], "", False):
        assert g.config_digest({**HOSTCFG, key: other}, CFG, []) != g.config_digest(before, CFG, [])


# ── audit: the extra inventory rows ─────────────────────────────────────────

def test_a_queued_at_job_fails(tmp_path):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    assert labels(run_audit(w, marker))["no queued `at` job"] is True
    w.atq = out("3\tSat Dec 20 03:00:00 2026 a root\n")
    assert labels(run_audit(w, marker))["no queued `at` job"] is False


def test_an_unavailable_atq_passes_only_when_no_at_spool_can_hold_a_job(tmp_path):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    w.atq = out("", rc=127, stderr="not found")
    label = "no queued `at` job"
    assert labels(run_audit(w, marker, at_spool_dirs=(str(tmp_path / "no-at"),)))[label] is True       # `at` not installed: no spool exists
    spool = tmp_path / "atjobs"
    spool.mkdir()
    (spool / ".SEQ").write_text("0")
    assert labels(run_audit(w, marker, at_spool_dirs=(str(tmp_path / "no-at"), str(spool))))[label] is True   # installed, empty
    (spool / "a0000101234567").write_text("job")
    assert labels(run_audit(w, marker, at_spool_dirs=(str(spool),)))[label] is False                  # a queued job file
    os.remove(spool / "a0000101234567")
    notdir = tmp_path / "at-file"
    notdir.write_text("x")
    assert labels(run_audit(w, marker, at_spool_dirs=(str(notdir),)))[label] is False
    os.chmod(spool, 0)
    if os.geteuid() != 0:                                                                              # root can always read it
        assert labels(run_audit(w, marker, at_spool_dirs=(str(spool),)))[label] is False
    os.chmod(spool, 0o755)
    # a failing atq with a working one is not confused: a successful empty atq never looks at the spool
    w.atq = out("")
    (spool / "j").write_text("job")
    assert labels(run_audit(w, marker, at_spool_dirs=(str(spool),)))[label] is True


def test_boot_scripts_units_and_wants_links_naming_the_gateway_or_a_docker_start_fail(tmp_path):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    cases = {"rc.local": "#!/bin/sh\ndocker start ibkr-gateway\n", "init.d/x": "#!/bin/sh\ndocker run -d something\n",
             "system/foo.service": "[Service]\nExecStart=/usr/bin/docker compose up\n", "system/ok.service": "[Service]\nExecStart=/bin/true\n"}
    for rel, text in cases.items():
        root = tmp_path / ("tree_" + rel.replace("/", "_"))
        (root / pathlib.Path(rel).parent).mkdir(parents=True)
        (root / rel).write_text(text)
        res = run_audit(w, marker, boot_paths=(str(root),))
        failing = not labels(res)[f"no gateway/ibkr/docker-start content in {root}"]
        assert failing == (rel != "system/ok.service"), rel
    wants = tmp_path / "wants" / "multi-user.target.wants"
    wants.mkdir(parents=True)
    (wants / "ibkr-up.service").symlink_to("/nonexistent")
    assert not labels(run_audit(w, marker, boot_paths=(str(tmp_path / "wants"),)))[f"no gateway/ibkr/docker-start content in {tmp_path / 'wants'}"]
    commented = tmp_path / "commented"
    commented.mkdir()
    (commented / "x").write_text("# docker start ibkr-gateway (old note)\n")
    assert labels(run_audit(w, marker, boot_paths=(str(commented),)))[f"no gateway/ibkr/docker-start content in {commented}"]
    assert labels(run_audit(w, marker, boot_paths=(str(tmp_path / "absent"),)))[f"no gateway/ibkr/docker-start content in {tmp_path / 'absent'}"]


def test_lingering_users_and_extra_docker_contexts_fail(tmp_path):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    linger = tmp_path / "linger"
    ctx = tmp_path / "ctx"
    linger.mkdir()
    ctx.mkdir()
    assert not run_audit(w, marker, linger_dir=str(linger), context_dirs=(str(ctx),)).failed
    (linger / "alice").write_text("")
    (ctx / "abc123").write_text("{}")
    res = run_audit(w, marker, linger_dir=str(linger), context_dirs=(str(ctx),))
    assert not labels(res)["no lingering systemd user (user units could start at boot)"] and not labels(res)["no second Docker context"]


PEER_MOUNTS = "no container mounts the Docker socket, the host root, a system path or an opaque volume (a container that can reach the host can start the gateway)"
PEER_ESCAPE = "no container can escape to the host (privileged, host pid or user namespace, escape capability)"
API_LABEL = "the Docker API is not exposed beyond the default local socket (daemon.json, docker unit and drop-ins)"


def _peer(w, mounts=None, hostcfg=None):
    if mounts is not None:
        w.inspect[(CID_OTHER, "{{json .Mounts}}")] = json.dumps(mounts)
    if hostcfg is not None:
        w.inspect[(CID_OTHER, "{{json .HostConfig}}")] = json.dumps(hostcfg)


def _detail(res, label):
    line = next(ln for ln in res.lines if label in ln)
    return line.split(" (", 1)[1].rstrip(")") if " (" in line.split(label, 1)[1] else ""


@pytest.mark.parametrize("path", ["/proc", "/sys", "/dev", "/etc", "/usr", "/var/run", "/"])
def test_a_peer_bind_of_a_host_takeover_path_is_a_failure_with_a_fixed_reason(tmp_path, path):
    w = World(tmp_path)
    _peer(w, [{"Type": "bind", "Source": path, "Destination": "/z"}])
    res = run_audit(w, files(tmp_path, w)["marker"])
    assert not labels(res)[PEER_MOUNTS] and ("docker_socket_or_host_root=1" in _detail(res, PEER_MOUNTS) or "dangerous_host_path=1" in _detail(res, PEER_MOUNTS)
                                              or "unresolvable_bind=1" in _detail(res, PEER_MOUNTS)), (path, res.lines)


def test_a_symlink_to_a_system_path_a_missing_path_and_a_non_absolute_source_all_fail_but_an_ordinary_directory_passes(tmp_path):
    ordinary = tmp_path / "data"
    ordinary.mkdir()
    link = tmp_path / "toproc"
    link.symlink_to("/proc")
    for source, ok in [(str(ordinary), True), (str(link), False), (str(tmp_path / "missing"), False), ("relative/dir", False)]:
        w = World(tmp_path)
        _peer(w, [{"Type": "bind", "Source": source, "Destination": "/z"}])
        assert labels(run_audit(w, files(tmp_path, w)["marker"]))[PEER_MOUNTS] is ok, source


def test_a_peer_docker_socket_mount_names_its_reason_and_never_an_id(tmp_path):
    w = World(tmp_path)
    _peer(w, [{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}])
    res = run_audit(w, files(tmp_path, w)["marker"])
    assert "docker_socket_or_host_root=1" in _detail(res, PEER_MOUNTS)
    assert CID_OTHER not in "\n".join(res.lines)


def test_peer_problem_counts_aggregate_by_reason(tmp_path):
    w = World(tmp_path)
    w.containers = {CID_OTHER: "a-peer", "d" * 12: "b-peer", "e" * 12: "c-peer"}
    for cid in ("d" * 12, "e" * 12):
        for k in ("{{.Config.Image}}", "{{json .Config.Labels}}", "{{json .Mounts}}", "{{json .HostConfig}}"):
            w.inspect[(cid, k)] = w.inspect[(CID_OTHER, k)]
    w.inspect[(CID_OTHER, "{{json .Mounts}}")] = json.dumps([{"Type": "bind", "Source": "/proc", "Destination": "/p"}])
    w.inspect[("d" * 12, "{{json .Mounts}}")] = json.dumps([{"Type": "bind", "Source": "/proc", "Destination": "/p"}])
    w.inspect[("e" * 12, "{{json .Mounts}}")] = json.dumps([{"Type": "volume", "Name": "nope", "Source": "/x", "Destination": "/v"}])
    detail = _detail(run_audit(w, files(tmp_path, w)["marker"]), PEER_MOUNTS)
    assert "opaque_volume=1" in detail and ("dangerous_host_path=2" in detail or "unresolvable_bind=2" in detail or "docker_socket_or_host_root=2" in detail)


@pytest.mark.parametrize("name,hostcfg,reason", [
    ("privileged", {"Privileged": True, "PidMode": "", "CapAdd": None}, "privileged"),
    ("privileged unreadable value", {"Privileged": None, "PidMode": "", "CapAdd": None}, "privileged"),
    ("host pid", {"Privileged": False, "PidMode": "host", "CapAdd": None}, "host_pid"),
    ("host userns", {"Privileged": False, "PidMode": "", "UsernsMode": "host", "CapAdd": None}, "host_userns"),
    ("SYS_ADMIN", {"Privileged": False, "PidMode": "", "CapAdd": ["SYS_ADMIN"]}, "escape_capability"),
    ("CAP_SYS_PTRACE spelling", {"Privileged": False, "PidMode": "", "CapAdd": ["CAP_SYS_PTRACE"]}, "escape_capability"),
    ("ALL", {"Privileged": False, "PidMode": "", "CapAdd": ["ALL"]}, "escape_capability"),
    ("DAC_READ_SEARCH", {"Privileged": False, "PidMode": "", "CapAdd": ["dac_read_search"]}, "escape_capability"),
    ("capadd not a list", {"Privileged": False, "PidMode": "", "CapAdd": "SYS_ADMIN"}, "escape_capability"),
    ("hostconfig unreadable", None, "hostconfig_unreadable"),
], ids=lambda x: x if isinstance(x, str) and " " in x or isinstance(x, str) and x.isupper() else "")
def test_a_peer_that_could_escape_to_the_host_fails_with_a_reason(tmp_path, name, hostcfg, reason):
    w = World(tmp_path)
    if hostcfg is None:
        del w.inspect[(CID_OTHER, "{{json .HostConfig}}")]
    else:
        _peer(w, hostcfg=hostcfg)
    res = run_audit(w, files(tmp_path, w)["marker"])
    assert not labels(res)[PEER_ESCAPE] and f"{reason}=1" in _detail(res, PEER_ESCAPE), (name, res.lines)


def test_ordinary_peer_privileges_pass(tmp_path):
    w = World(tmp_path)
    _peer(w, hostcfg={"Privileged": False, "PidMode": "", "UsernsMode": "", "CapAdd": ["NET_BIND_SERVICE", "CHOWN"]})
    assert labels(run_audit(w, files(tmp_path, w)["marker"]))[PEER_ESCAPE] is True


def test_docker_api_exposure_in_daemon_json_units_and_dropins_fails(tmp_path):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    cfg = tmp_path / "daemon.json"
    for text, ok in [('{"hosts": ["fd://"]}', True), ('{"hosts": ["unix:///var/run/docker.sock"]}', True), ("{}", True), ("", True),
                     ('{"hosts": ["fd://", "tcp://0.0.0.0:2375"]}', False), ('{"hosts": ["unix:///tmp/other.sock"]}', False),
                     ('{"hosts": "tcp://x"}', False), ("not json", False), ("[1]", False), ('{"hosts": [5]}', False)]:
        cfg.write_text(text)
        assert labels(run_audit(w, marker, docker_daemon_json=str(cfg)))[API_LABEL] is ok, text
    units = tmp_path / "units"
    (units / "docker.service.d").mkdir(parents=True)
    unit = units / "docker.service"
    for text, ok in [("ExecStart=/usr/bin/dockerd -H fd:// --containerd=/run/containerd/containerd.sock\n", True),
                     ("ExecStart=/usr/bin/dockerd -H fd:// -H tcp://0.0.0.0:2375\n", False), ("ExecStart=/usr/bin/dockerd --host=tcp://127.0.0.1:2376\n", False),
                     ("ExecStart=/usr/bin/dockerd -H unix:///var/run/docker.sock -H 0.0.0.0\n", False), ("# ExecStart=/usr/bin/dockerd -H tcp://0.0.0.0:2375\n", True)]:
        unit.write_text(text)
        assert labels(run_audit(w, marker, docker_unit_paths=(str(unit),)))[API_LABEL] is ok, text
    unit.write_text("ExecStart=/usr/bin/dockerd -H fd://\n")
    (units / "docker.service.d" / "override.conf").write_text("[Service]\nExecStart=\nExecStart=/usr/bin/dockerd -H tcp://0.0.0.0:2375\n")
    assert labels(run_audit(w, marker, docker_unit_paths=(str(unit), str(units / "docker.service.d"))))[API_LABEL] is False
    sock = tmp_path / "docker.socket"
    for text, ok in [("[Socket]\nListenStream=/run/docker.sock\n", True), ("[Socket]\nListenStream=/var/run/docker.sock\n", True),
                     ("[Socket]\nListenStream=0.0.0.0:2375\n", False), ("[Socket]\nListenStream=/tmp/extra.sock\n", False)]:
        sock.write_text(text)
        assert labels(run_audit(w, marker, docker_unit_paths=(str(sock),)))[API_LABEL] is ok, text


def test_an_unreadable_docker_config_file_fails(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    w = World(tmp_path)
    cfg = tmp_path / "daemon.json"
    cfg.write_text("{}")
    os.chmod(cfg, 0)
    assert labels(run_audit(w, files(tmp_path, w)["marker"], docker_daemon_json=str(cfg)))[API_LABEL] is False


def test_the_strict_gateway_and_holder_policy_is_unchanged_binds_are_never_allowed(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    ordinary = tmp_path / "data"
    ordinary.mkdir()
    w.inspect[(CID_GW, "{{json .Mounts}}")] = json.dumps(MOUNTS + [{"Type": "bind", "Source": str(ordinary), "Destination": "/z"}])
    res = run_gate(w, f)
    assert not labels(res)["gateway effective configuration readable"] and not labels(res)[SECOND]


# ── isolated runtime: the real script with fake system programs ─────────────

def fake_bin(tmp_path, world_json):
    b = tmp_path / "bin"
    b.mkdir()
    (b / "docker").write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, sys
        W = json.load(open({str(world_json)!r}))
        a = sys.argv[1:]
        assert a[:2] == ["--host", "unix:///var/run/docker.sock"], a
        a = a[2:]
        if a[0] == "ps":
            print("\\n".join(f"{{c}} {{n}}" for c, n in W["containers"].items()))
        elif a[0] == "inspect":
            key = a[3] + "|" + a[2]
            if key not in W["inspect"]:
                sys.exit(1)
            print(W["inspect"][key])
        else:
            sys.exit(99)
    """))
    (b / "nsenter").write_text(f"#!{sys.executable}\nimport json,sys\nprint(json.dumps(json.load(open({str(world_json)!r}))['nft']))\n")
    (b / "nft").write_text(f"#!{sys.executable}\nimport json,sys\nprint(json.dumps(json.load(open({str(world_json)!r}))['nft']))\n")
    (b / "systemctl").write_text(f"#!{sys.executable}\nimport json,sys\nW=json.load(open({str(world_json)!r}))\nprint(W['units'] if sys.argv[1]=='list-unit-files' else W['timers'])\n")
    (b / "crontab").write_text(f"#!{sys.executable}\nimport json,sys\nsys.stdout.write(json.load(open({str(world_json)!r}))['crontab'])\n")
    for f in b.iterdir():
        f.chmod(0o755)
    return b


def _root_prefix():
    import shutil
    if os.geteuid() == 0:
        return []
    return ["sudo", "-n"] if shutil.which("sudo") else None


def test_isolated_runtime_the_real_script_audits_and_refuses_with_fake_system_programs(tmp_path):
    world = {"containers": {CID_GW: "ibkr-gateway"}, "inspect": {f"{CID_GW}|{{{{json .HostConfig.RestartPolicy}}}}": json.dumps({"Name": "always"}),
                                                                     f"{CID_GW}|{{{{json .Config.Labels}}}}": "{}"},
             "nft": NFT_DOC, "units": "ssh.service enabled", "timers": "", "crontab": ""}
    import shutil
    prefix = _root_prefix()
    if prefix is None or not shutil.which("unshare"):
        assert not os.environ.get("CI"), "CI must be able to run the isolated runtime test"
        pytest.skip("this machine cannot create a mount namespace (not CI)")
    wj = tmp_path / "world.json"
    wj.write_text(json.dumps(world))
    b = fake_bin(tmp_path, wj)
    # The script pins its own PATH, so the fake programs are bind-mounted over the first directory on it inside a private mount
    # namespace (nothing outside the namespace changes).
    def real(cmd):
        wrapped = f"mount --bind {b} /usr/local/sbin && exec {sys.executable} {SCRIPT} {cmd}"
        return subprocess.run(prefix + ["unshare", "--mount", "--propagation", "private", "sh", "-c", wrapped], capture_output=True, text=True, timeout=60)
    audit = real("audit")
    assert audit.returncode == 1 and "AUDIT FAILED" in audit.stdout and "[MANUAL]" in audit.stdout and "[FAIL] manual-start marker is a regular file" in audit.stdout
    assert "container #1 restart policy is exactly 'no'" in audit.stdout and "[FAIL] container #1 restart" in audit.stdout
    gate = real("gate")
    assert gate.returncode == 1 and "GATE: REFUSED" in gate.stdout and "docker start" not in gate.stdout


def test_isolated_runtime_the_script_refuses_to_run_as_a_non_root_user(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("this check needs a non-root user")
    res = subprocess.run([sys.executable, str(SCRIPT), "audit"], capture_output=True, text=True, timeout=60)
    assert res.returncode == 2 and "run as root" in res.stderr


@pytest.mark.parametrize("field,label", [
    ("HostConfig.CapAdd", "gateway has no added capabilities"),
    ("HostConfig.PortBindings", "gateway publishes no ports"),
    ("Config.Entrypoint", "entrypoint and command readable"),
    ("Config.Cmd", "entrypoint and command readable"),
])
@pytest.mark.parametrize("bad", [None, "{malformed", ""])
def test_missing_inspection_is_distinct_from_valid_json_null(tmp_path, field, label, bad):
    w = World(tmp_path)
    key = (CID_GW, "{{json ." + field + "}}")
    if bad is None:
        del w.inspect[key]
    else:
        w.inspect[key] = bad
    result = run_gate(w, files(tmp_path, w))
    assert result.failed and result.results[label] is False
    if field.startswith("Config."):
        assert not result.results["root-owned start approval binds the policies, image digest, command and both effective configurations"]
    assert sum(call[-2:] == list(reversed(key)) for call in w.calls) == 1

def test_transient_audit_failure_survives_second_pass(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    def unstable(argv):
        if argv[3:4] == ["ps"] and not getattr(w, "lost_read", False):
            w.lost_read = True
            return out(rc=1)
        return w(argv)
    result = g.gate_stable(unstable, **f, owner_uid=UID)
    assert result.results["startup-bypass audit passes"]
    assert not result.results["first pass failed: startup-bypass audit passes"]


def test_same_short_gateway_id_different_full_identity_fails(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    def replaced(argv):
        result = w(argv)
        if argv[-2:] == ["{{.Id}}", CID_GW]:
            w.inspect[CID_GW, "{{.Id}}"] = CID_GW + "d"*52
        return result
    result = g.gate_stable(replaced, **f, owner_uid=UID)
    assert not result.results["identities and digests are identical across two consecutive runs"]

@pytest.mark.parametrize("volume", [["local", {"device": "/", "o": "bind"}], ["local", {"device": "/"}], ["external", None]])
def test_disguised_volume_or_other_driver_refuses(tmp_path, volume):
    w = World(tmp_path)
    f = files(tmp_path, w)
    w.volume = json.dumps(volume + [MOUNTS[0]["Source"]])
    assert not run_gate(w, f).results[SECOND]


def test_mount_metadata_is_bound_and_only_exact_volume_inspect_allowed(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    w.volume = json.dumps(["local", {}, MOUNTS[0]["Source"]])
    assert not run_gate(w, f).results[SECOND]
    for name in ("--help", "../outside", "name with spaces", ""):
        assert not g.allowed(g.DOCKER + ["volume", "inspect", "-f", g.VOLUME_FORMAT, name])


def test_socket_alias_in_peer_and_symlinked_gateway_bind_are_refused(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    alias = tmp_path / "alias"
    alias.symlink_to("/")
    bind = dict(Type="bind", Source=str(alias), Destination="/alias")
    w.inspect[CID_OTHER, "{{json .Mounts}}"] = json.dumps([bind])
    assert run_audit(w, f["marker"]).failed
    w.inspect[CID_GW, "{{json .Mounts}}"] = json.dumps([bind])
    assert not run_gate(w, f).results[SECOND]
    alias.unlink()
    assert run_audit(w, f["marker"]).failed


# ── the gateway's one allowed bind: its password secret ──────────────────────

GW_MOUNTS = "{{json .Mounts}}"
GATEWAY_ISOLATION = "gateway effective configuration cannot defeat the isolation"
GATEWAY_READABLE = "gateway effective configuration readable"


@pytest.fixture(autouse=True)
def image_user_is_the_test_user(monkeypatch):
    """The test cannot chown to the image's uid, so the test user plays it."""
    monkeypatch.setattr(g, "GATEWAY_UID", UID)


def secret_file(tmp_path, *, mode=0o600, name="ibkr_password"):
    d = tmp_path / "secrets"
    d.mkdir(exist_ok=True)
    d.chmod(0o700)
    f = d / name
    f.write_text("dummy-not-a-real-password\n")
    f.chmod(mode)
    return str(f)


def secret_mount(source, **over):
    m = {"Type": "bind", "Source": source, "Destination": g.SECRET_DEST, "Mode": "ro", "RW": False, "Propagation": "rprivate"}
    m.update(over)
    return m


def with_secret(w, mount, binds=None):
    w.inspect[(CID_GW, GW_MOUNTS)] = json.dumps(MOUNTS + [mount])
    if binds is not None:
        cfg = json.loads(w.inspect[(CID_GW, "{{json .HostConfig}}")])
        cfg["Binds"] = binds
        w.inspect[(CID_GW, "{{json .HostConfig}}")] = json.dumps(cfg)


def gateway_labels(w, f):
    r = labels(run_gate(w, f))
    return r[GATEWAY_READABLE], r[GATEWAY_ISOLATION]


def test_the_exact_compose_file_secret_mount_is_accepted_for_the_gateway_only(tmp_path):
    src = secret_file(tmp_path)
    w = World(tmp_path)
    f = files(tmp_path, w)
    with_secret(w, secret_mount(src), binds=[f"{src}:{g.SECRET_DEST}:ro"])
    assert gateway_labels(w, f) == (True, True)
    # The holder never gets the exception.
    w2 = World(tmp_path)
    f2 = files(tmp_path, w2)
    w2.inspect[(CID_HOLD, GW_MOUNTS)] = json.dumps([secret_mount(src)])
    assert not labels(run_gate(w2, f2))["holder effective configuration readable"]


@pytest.mark.parametrize("change", [
    {"Destination": "/run/secrets/other"}, {"Destination": "/etc/passwd"}, {"RW": True}, {"RW": None}, {"Propagation": "rshared"},
    {"Type": "volume"}, {"Source": "relative/path"}, {"Source": ""}, {"Source": None}, {"Source": "/var/run/docker.sock"},
])
def test_secret_mount_fields_that_are_not_exact_are_refused(tmp_path, change):
    src = secret_file(tmp_path)
    w = World(tmp_path)
    f = files(tmp_path, w)
    with_secret(w, secret_mount(src, **change))
    assert not gateway_labels(w, f)[0]


def test_unsafe_secret_files_are_refused(tmp_path):
    cases = {}
    cases["group readable"] = secret_file(tmp_path / "a", mode=0o640) if (tmp_path / "a").mkdir() is None else None
    cases["world readable"] = secret_file(tmp_path / "b", mode=0o644) if (tmp_path / "b").mkdir() is None else None
    cases["executable"] = secret_file(tmp_path / "c", mode=0o700) if (tmp_path / "c").mkdir() is None else None
    for why, src in cases.items():
        w = World(tmp_path)
        f = files(tmp_path, w)
        with_secret(w, secret_mount(src))
        assert not gateway_labels(w, f)[0], why
    # 0400 and 0600 are the only accepted modes.
    for mode in (0o400, 0o600):
        d = tmp_path / f"ok{mode}"
        d.mkdir()
        w = World(tmp_path)
        f = files(tmp_path, w)
        with_secret(w, secret_mount(secret_file(d, mode=mode)))
        assert gateway_labels(w, f)[0], oct(mode)


def test_symlinked_missing_hardlinked_directory_and_exposed_parent_secrets_are_refused(tmp_path):
    real = secret_file(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(real)
    linked_dir = tmp_path / "linkdir"
    linked_dir.symlink_to(pathlib.Path(real).parent)
    hard = pathlib.Path(real).parent / "second_name"
    os.link(real, hard)                                                 # two names for one inode
    exposed = tmp_path / "exposed"
    exposed.mkdir()
    exposed.chmod(0o777)
    exposed_file = exposed / "ibkr_password"
    exposed_file.write_text("x")
    exposed_file.chmod(0o600)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    secret_file(fresh)                                                  # a clean single-link file in a clean directory...
    grand = tmp_path / "grandlink"
    grand.symlink_to(fresh)                                             # ...reached through a symlink higher up
    bad = {"symlinked ancestor": str(grand / "secrets" / "ibkr_password"), "symlink": str(link), "symlinked directory": str(linked_dir / "ibkr_password"), "missing": str(tmp_path / "nope"),
           "hardlinked": real, "directory": str(pathlib.Path(real).parent), "world-writable parent": str(exposed_file)}
    for why, src in bad.items():
        w = World(tmp_path)
        f = files(tmp_path, w)
        with_secret(w, secret_mount(src))
        assert not gateway_labels(w, f)[0], why


def test_the_secret_exception_is_not_a_general_bind_exception(tmp_path):
    src = secret_file(tmp_path)
    other = tmp_path / "data"
    other.mkdir()
    # a second secret mount, or any other bind next to the secret, is still forbidden
    for extra in (secret_mount(src), {"Type": "bind", "Source": str(other), "Destination": "/z", "RW": False}):
        w = World(tmp_path)
        f = files(tmp_path, w)
        w.inspect[(CID_GW, GW_MOUNTS)] = json.dumps(MOUNTS + [secret_mount(src), extra])
        assert not gateway_labels(w, f)[0]


def test_hostconfig_binds_cannot_smuggle_more_than_the_verified_secret(tmp_path):
    src = secret_file(tmp_path)
    for binds in ([f"{src}:{g.SECRET_DEST}"], [f"{src}:{g.SECRET_DEST}:rw"], [f"{src}:/other:ro"], ["/etc:/hostetc:ro"],
                  [f"{src}:{g.SECRET_DEST}:ro", "/:/host:ro"], ["/var/run/docker.sock:/s:ro"]):
        w = World(tmp_path)
        f = files(tmp_path, w)
        with_secret(w, secret_mount(src), binds=binds)
        assert gateway_labels(w, f)[1] is False, binds
    for binds in ([f"{src}:{g.SECRET_DEST}:ro"], [f"{src}:{g.SECRET_DEST}:ro,rprivate"]):
        w = World(tmp_path)
        f = files(tmp_path, w)
        with_secret(w, secret_mount(src), binds=binds)
        assert gateway_labels(w, f) == (True, True), binds


def test_the_approval_binds_the_secret_source_path(tmp_path):
    a, b = tmp_path / "x", tmp_path / "y"
    a.mkdir(), b.mkdir()
    digests = []
    for d in (a, b):
        src = secret_file(d)
        mounts = g._verified_mounts(lambda argv: None, [secret_mount(src)], strict=True, allow_secret=True, owner_uid=UID)
        assert mounts and mounts[0]["Source"] == src
        digests.append(g.config_digest(HOSTCFG, CFG, mounts))
    assert digests[0] != digests[1]
    # without the explicit allowance the same mount is refused at the primitive level
    assert g._verified_mounts(lambda argv: None, [secret_mount(src)], strict=True) is None


def test_foreign_owner_is_refused_by_the_primitive(tmp_path):
    src = secret_file(tmp_path)
    assert g._secret_bind_ok(secret_mount(src), UID)
    assert not g._secret_bind_ok(secret_mount(src), UID + 1)          # the directory must be root's
    assert not g._secret_bind_ok("not a dict", UID)



# ── the private path: filter chain, receipt, members, protection ─────────────

P = g.gateway_path_checks


def failed(tmp_path, mutate=None, after=None):
    w = World(tmp_path)
    f = files(tmp_path, w)
    if mutate:
        mutate(w)
    if after:
        after(f)
    res = run_gate(w, f)
    return res, {k for k, v in res.results.items() if not v}


def test_the_complete_positive_world_passes_every_path_check(tmp_path):
    res, bad = failed(tmp_path)
    assert not bad & {P.LAYOUT, P.BINDING, P.SAFE, P.MEMBERS, P.PROTECTED}, bad


def _state(w, cid, **kw):
    w.records[cid[:12]]["State"].update(**kw)


def _attach(w, cid, key, **kw):
    w.records[cid[:12]]["NetworkSettings"]["Networks"][BROKER_NET].update(**{key: kw["value"]})
    w.networks[BROKER_NET]["Containers"][cid][{"EndpointID": "EndpointID", "MacAddress": "MacAddress",
                                               "IPAddress": "IPv4Address"}[key]] = kw["value"] + ("/24" if key == "IPAddress" else "")


def _move_network(w):
    w.networks[BROKER_NET]["Id"] = "6" * 64
    for cid in (HOLD_FULL, CID_BACK):
        w.records[cid[:12]]["NetworkSettings"]["Networks"][BROKER_NET]["NetworkID"] = "6" * 64


BINDING_DEFECTS = {
    "same pid, restarted": lambda w: _state(w, CID_BACK, StartedAt="2026-12-22T09:00:00Z"),
    "holder restarted": lambda w: _state(w, HOLD_FULL, StartedAt="2026-12-22T09:00:00Z"),
    "backend new pid": lambda w: _state(w, CID_BACK, Pid=5555),
    "replaced network": _move_network,
    "new endpoint": lambda w: _attach(w, CID_BACK, "EndpointID", value="7" * 64),
    "new mac": lambda w: (_attach(w, CID_BACK, "MacAddress", value="02:00:00:00:00:09"),
                          w.peers["4243"][0].update(address="02:00:00:00:00:09")),
    "new address": lambda w: (_attach(w, CID_BACK, "IPAddress", value="10.250.240.99"),
                              w.peers["4243"][0].update(addr_info=[dict(family="inet", local="10.250.240.99")])),
    "new veth": lambda w: w.links[1].update(ifname="vethnew"),
    "holder interface renamed": lambda w: w.peers["4242"][0].update(ifname="eth7"),
    "gateway has started": lambda w: _state(w, GW_ID, Status="exited", StartedAt="2026-12-22T09:00:00Z"),
    "gateway left the holder": lambda w: w.records[GW_ID[:12]]["HostConfig"].update(NetworkMode="bridge"),
    "restart policy changed": lambda w: w.records[CID_BACK[:12]]["HostConfig"]["RestartPolicy"].update(Name="always"),
    "backend unreadable": lambda w: w.records.pop(CID_BACK[:12]),
}


@pytest.mark.parametrize("name", sorted(BINDING_DEFECTS))
def test_any_live_change_voids_the_receipt_and_protection(tmp_path, name):
    bad = failed(tmp_path, BINDING_DEFECTS[name])[1]
    assert {P.BINDING, P.PROTECTED} <= bad, (name, bad)


def test_a_changed_namespace_voids_the_receipt(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    f["path_readlink"] = lambda p: "net:[4026539999]" if "/4243/" in p else path_readlink(p)
    res = run_gate(w, f)
    assert res.results[P.BINDING] is False and res.results[P.PROTECTED] is False


def _edit_receipt(change):
    def after(f):
        body = json.loads(pathlib.Path(f["endpoint_binding"]).read_text())
        change(body)
        _rewrite(f["endpoint_binding"], json.dumps(body))
    return after


RECEIPTS = {
    "processes only": _edit_receipt(lambda b: [b.pop(k) for k in list(b) if k != "processes"]),
    "no start time": _edit_receipt(lambda b: b["processes"][1].pop("started")),
    "no namespace": _edit_receipt(lambda b: b["processes"][0].pop("netns")),
    "other guard fingerprint": _edit_receipt(lambda b: b.update(host="0" * 64)),
    "other layout": _edit_receipt(lambda b: b.update(filter_layout="0" * 64)),
    "other gateway": _edit_receipt(lambda b: b.update(gateway_id="8" * 64)),
    "extra field": _edit_receipt(lambda b: b.update(note="x")),
    "duplicate key": lambda f: _rewrite(f["endpoint_binding"], pathlib.Path(f["endpoint_binding"]).read_text()
                                        .replace('{"actual"', '{"schema":1,"actual"', 1)),
    "not json": lambda f: _rewrite(f["endpoint_binding"], "nonsense"),
    "exposed": lambda f: os.chmod(f["endpoint_binding"], 0o644),
    "missing": lambda f: os.remove(f["endpoint_binding"]),
}


@pytest.mark.parametrize("name", sorted(RECEIPTS))
def test_an_incomplete_or_altered_receipt_refuses(tmp_path, name):
    bad = failed(tmp_path, after=RECEIPTS[name])[1]
    assert {P.BINDING, P.PROTECTED} <= bad, (name, bad)


@pytest.mark.parametrize("key", ["BROKER_WRITES_ENABLED", "EXECUTION_ENABLED"])
def test_a_backend_that_is_not_read_only_refuses(tmp_path, key):
    def unsafe(w):
        env = w.records[CID_BACK[:12]]["Config"]["Env"]
        env[:] = [e for e in env if not e.startswith(key)] + [key + "=true"]
    assert {P.SAFE, P.PROTECTED} <= failed(tmp_path, unsafe)[1]


def _net(name, **kw):
    return lambda w: w.networks[name].update(**kw)


TOPOLOGY = {
    "command fails": lambda w: w.networks.update({EGRESS_NET: None}),
    "wrong name": _net(EGRESS_NET, Name="other"),
    "bad id": _net(EGRESS_NET, Id="short"),
    "broker not internal": _net(BROKER_NET, Internal=False),
    "ipv6 on": _net(BROKER_NET, EnableIPv6=True),
    "wrong bridge": _net(BROKER_NET, Options={"com.docker.network.bridge.name": "br0",
                                              "com.docker.network.bridge.enable_icc": "false"}),
    "icc on": _net(EGRESS_NET, Options={"com.docker.network.bridge.name": "olbosibkr1",
                                        "com.docker.network.bridge.enable_icc": "true"}),
    "malformed member": lambda w: w.networks[BROKER_NET]["Containers"].update({"f" * 64: {}}),
    "stranger": lambda w: w.networks[BROKER_NET]["Containers"].update(
        {"f" * 64: dict(EndpointID="9" * 64, MacAddress="02:00:00:00:00:08", IPv4Address="10.250.240.50/24")}),
    "backend on egress": lambda w: w.networks[EGRESS_NET]["Containers"].update(
        {CID_BACK: dict(EndpointID="9" * 64, MacAddress="02:00:00:00:00:08", IPv4Address="10.250.241.50/24")}),
    "backend missing": lambda w: w.networks[BROKER_NET]["Containers"].pop(CID_BACK),
}


@pytest.mark.parametrize("name", sorted(TOPOLOGY))
def test_an_unverified_or_unplanned_topology_is_never_protected(tmp_path, name):
    bad = failed(tmp_path, TOPOLOGY[name])[1]
    assert {P.MEMBERS, P.PROTECTED} <= bad, (name, bad)


def test_only_a_verified_empty_topology_is_protected_without_guards(tmp_path):
    def empty(w):
        w.filter = BASELINE
        for net in w.networks.values():
            net["Containers"] = None
    res, bad = failed(tmp_path, empty)
    assert P.PROTECTED not in bad and {P.BINDING, P.MEMBERS, P.LAYOUT} <= bad       # still refused elsewhere

    def empty_but_unreadable(w):
        empty(w)
        w.networks[EGRESS_NET] = None
    res, bad = failed(tmp_path, empty_but_unreadable)
    assert P.PROTECTED in bad and any("quarantine_apply.py status" in line for line in res.lines)


def test_attached_endpoints_without_verified_guards_are_never_protected(tmp_path):
    assert P.PROTECTED in failed(tmp_path, lambda w: setattr(w, "filter", BASELINE))[1]
    assert P.LAYOUT in failed(tmp_path, lambda w: setattr(w, "filter", w.filter + "-A DOCKER-FORWARD -j ACCEPT\n"))[1]
    assert P.LAYOUT in failed(tmp_path, lambda w: setattr(w, "filter", None))[1]
    for key in ("filter_baseline", "filter_owned"):
        assert P.PROTECTED in failed(tmp_path, after=lambda f, key=key: os.remove(f[key]))[1]


def test_a_republished_receipt_between_the_passes_is_drift_even_though_each_pass_is_valid(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    seen = []

    def republished(argv):
        if argv == ["iptables", "-S"]:
            seen.append(argv)
            if len(seen) == 2:        # the backend restarted and a matching receipt was published
                _state(w, CID_BACK, StartedAt="2026-12-22T09:00:00Z")
                body = json.loads(pathlib.Path(f["endpoint_binding"]).read_text())
                body["processes"][1]["started"] = "2026-12-22T09:00:00Z"
                _rewrite(f["endpoint_binding"], json.dumps(body))
        return w(argv)
    res = g.gate_stable(republished, owner_uid=UID, **f)
    assert res.results[P.BINDING] is True and res.results[P.MEMBERS] is True
    assert any("identical across two consecutive runs" in k and not v for k, v in res.results.items())


def test_the_path_commands_are_read_only_and_the_record_paths_match_the_quarantine_tool():
    assert (P.FILTER_BASELINE, P.FILTER_OWNED, P.ENDPOINT_BINDING) == (qa.FILTER_BASELINE, qa.FILTER_OWNED, qa.ENDPOINT_BINDING)
    for argv in (["iptables", "-S"], ["ip", "-j", "-d", "link", "show"], g.DOCKER + ["network", "inspect", P.NETWORKS[0]],
                 g.DOCKER + ["inspect", "--type", "container", "a" * 64], ["nsenter", "-t", "4242", "-n", "ip", "-j", "addr", "show"]):
        assert g.allowed(argv), argv
    for argv in (["iptables", "-F"], ["iptables", "-S", "x"], ["iptables", "-A", "FORWARD"], ["ip", "link", "set", "x", "down"],
                 g.DOCKER + ["network", "inspect", "bridge"], g.DOCKER + ["network", "disconnect", P.NETWORKS[0]],
                 g.DOCKER + ["network", "rm", P.NETWORKS[0]], g.DOCKER + ["inspect", "--type", "container", "short"],
                 g.DOCKER + ["inspect", "--type", "image", "a" * 64],
                 ["nsenter", "-t", "4242", "-n", "ip", "link", "set", "eth0", "down"]):
        assert not g.allowed(argv), argv


def _ipam(name, value):
    return lambda w: w.networks[name].update(IPAM=value)


TOPOLOGY.update({
    "no scope": lambda w: w.networks[BROKER_NET].pop("Scope"),
    "swarm scope": _net(BROKER_NET, Scope="swarm"),
    "no ipam": lambda w: w.networks[EGRESS_NET].pop("IPAM"),
    "no subnet": _ipam(EGRESS_NET, {"Config": []}),
    "bad subnet": _ipam(EGRESS_NET, {"Config": [{"Subnet": "nonsense"}]}),
    "overlap": _ipam(EGRESS_NET, {"Config": [{"Subnet": "10.250.240.0/25"}]}),
    "no containers field": lambda w: w.networks[BROKER_NET].pop("Containers"),
})

EMPTY_DEFECTS = ["wrong name", "bad id", "broker not internal", "ipv6 on", "wrong bridge", "icc on", "command fails", "same id",
                 "no scope", "swarm scope", "no ipam", "no subnet", "bad subnet", "overlap", "no containers field"]


@pytest.mark.parametrize("name", EMPTY_DEFECTS)
def test_an_empty_but_unreviewed_topology_is_not_protected(tmp_path, name):
    """With nothing attached there is no receipt to lean on: the topology check alone decides."""
    def mutate(w):
        w.filter = BASELINE
        for net in w.networks.values():
            net["Containers"] = {}
        if name == "no containers field":
            w.networks[BROKER_NET].pop("Containers")
        elif name == "same id":
            w.networks[EGRESS_NET]["Id"] = BROKER_ID
        else:
            TOPOLOGY[name](w)
    assert P.PROTECTED in failed(tmp_path, mutate)[1]


def test_the_named_network_reads_must_show_the_receipt_endpoints(tmp_path):
    """The verifier reads networks by id; the gate's by-name reads must describe the same endpoints."""
    w = World(tmp_path)
    f = files(tmp_path, w)

    def by_name_differs(argv):
        if argv[:len(g.DOCKER)] == g.DOCKER and argv[-2:] == ["inspect", BROKER_NET]:
            net = json.loads(w(argv).stdout)[0]
            net["Containers"][CID_BACK]["EndpointID"] = "9" * 64
            return out(json.dumps([net]))
        return w(argv)
    res = g.gate(by_name_differs, owner_uid=UID, **f)
    assert res.results[P.BINDING] is True
    assert res.results[P.MEMBERS] is False and res.results[P.PROTECTED] is False


def test_the_password_must_belong_to_the_image_user_in_a_closed_directory(tmp_path, monkeypatch):
    src = secret_file(tmp_path)
    monkeypatch.setattr(g, "GATEWAY_UID", UID + 1)                     # owned by someone else, root included: unreadable or foreign
    assert not g._secret_bind_ok(secret_mount(src), UID)
    monkeypatch.setattr(g, "GATEWAY_UID", UID)
    for mode in (0o755, 0o750, 0o705):
        os.chmod(pathlib.Path(src).parent, mode)
        assert not g._secret_bind_ok(secret_mount(src), UID), oct(mode)
    os.chmod(pathlib.Path(src).parent, 0o700)
    assert g._secret_bind_ok(secret_mount(src), UID)


def test_the_shipped_image_user_is_1000():
    assert re.search(r"(?m)^GATEWAY_UID = 1000$", pathlib.Path(g.__file__).read_text())


# ── our own containers' reviewed read-only binds, with the shapes real Docker 29 reports for the real Compose files ─────────────

BACK = "e" * 12
OWN_HOSTCFG = {"Privileged": False, "PidMode": "", "CapAdd": None, "SecurityOpt": None, "NetworkMode": "app_isolated",
               "Binds": ["olbostrade_contabo_prod_models:/app/ml/model_registry:ro"],
               "Mounts": [{"Type": "bind", "Source": "/etc/olbos", "Target": "/host-olbos", "ReadOnly": True, "BindOptions": {}}]}
MARKER_BIND = {"Type": "bind", "Source": "/etc/olbos", "Destination": "/host-olbos", "Mode": "", "RW": False, "Propagation": "rprivate"}
SOURCE = "/var/lib/docker/volumes/olbostrade_contabo_prod_models/_data"
MODELS = {"Type": "volume", "Name": "olbostrade_contabo_prod_models", "Source": SOURCE, "Destination": "/app/ml/model_registry",
          "Driver": "local", "Mode": "ro", "RW": False, "Propagation": ""}


class OwnWorld(World):
    """Volumes answer with their own mountpoint; `add` creates a backend-like container."""
    def __call__(self, argv):
        if argv[3:5] == ["volume", "inspect"]:
            assert g.allowed(argv)
            return out(json.dumps(["local", None, f"/var/lib/docker/volumes/{argv[-1]}/_data"]))
        return super().__call__(argv)

    def add(self, cid=BACK, name="backend-x1", *, user="olbostrade", mounts=(MARKER_BIND, MODELS), **host):
        self.containers[cid] = name
        self.inspect.update({(cid, "{{.Config.Image}}"): "app:1", (cid, "{{json .Config.Labels}}"): "{}",
                             (cid, "{{json .Config}}"): json.dumps(dict(CFG, User=user)), (cid, "{{json .Mounts}}"): json.dumps(list(mounts)),
                             (cid, "{{json .HostConfig}}"): json.dumps(dict(OWN_HOSTCFG, **host))})


def own_world(tmp_path):
    w = OwnWorld(tmp_path)
    w.inspect[(CID_GW, "{{json .Mounts}}")] = "[]"
    return w


@pytest.fixture
def olbos_dir(monkeypatch):
    """/etc/olbos need not exist where the tests run; without the exemption it is a dangerous path."""
    monkeypatch.setattr(g, "_bind_reason", lambda source: "dangerous_host_path" if source.startswith("/etc") else None)


def test_our_backends_read_only_marker_bind_is_accepted(tmp_path, olbos_dir):
    w = own_world(tmp_path)
    w.add()
    res = run_audit(w, files(tmp_path, w)["marker"])
    assert labels(res)[PEER_MOUNTS], _detail(res, PEER_MOUNTS)
    assert any("1 of our own container(s)" in ln for ln in res.lines)


@pytest.mark.parametrize("change", [
    dict(mounts=(dict(MARKER_BIND, RW=True), MODELS)),
    dict(mounts=(dict(MARKER_BIND, RW=None), MODELS)),
    dict(mounts=(dict(MARKER_BIND, Source="/etc"), MODELS)),
    dict(mounts=(dict(MARKER_BIND, Source="/etc/olbos/secrets"), MODELS)),
    dict(mounts=(dict(MARKER_BIND, Destination="/elsewhere"), MODELS)),
    dict(mounts=(dict(MARKER_BIND, Propagation="rshared"), MODELS)),
    dict(mounts=(MARKER_BIND, dict(MARKER_BIND, Source="/etc/cron.d", Destination="/c"), MODELS)),
    dict(mounts=(MARKER_BIND, dict(MODELS, Source="/etc"))),
    dict(user=""), dict(user="root"), dict(user="0"), dict(user="0:1000"), dict(user="root:olbostrade"), dict(user=None),
    dict(Binds=["/etc:/host-etc:ro"]), dict(Binds="unreadable"),
    dict(CapAdd=["SYS_ADMIN"]), dict(Privileged=True), dict(PidMode="host"), dict(NetworkMode="host"),
    dict(SecurityOpt=["apparmor=unconfined"]), dict(Devices=[{"PathOnHost": "/dev/sda"}]),
])
def test_anything_beyond_that_one_bind_is_still_a_failure(tmp_path, olbos_dir, change):
    w = own_world(tmp_path)
    w.add(**change)
    assert not labels(run_audit(w, files(tmp_path, w)["marker"]))[PEER_MOUNTS]


def test_a_second_container_with_the_backends_bind_makes_both_fail(tmp_path, olbos_dir):
    w = own_world(tmp_path)
    w.add()
    w.add(cid="f" * 12, name="copycat")
    assert "dangerous_host_path=2" in _detail(run_audit(w, files(tmp_path, w)["marker"]), PEER_MOUNTS)


@pytest.mark.parametrize("ok", [True, False])
def test_the_gateways_password_bind_is_accepted_only_when_the_strict_secret_check_accepts_it(tmp_path, olbos_dir, monkeypatch, ok):
    secret = dict(MARKER_BIND, Source="/etc/olbos/secrets/ibkr_password", Destination=g.SECRET_DEST)
    monkeypatch.setattr(g, "_secret_bind_ok", lambda m, *a: ok and m == secret)
    w = own_world(tmp_path)
    w.inspect[(CID_GW, "{{json .Mounts}}")] = json.dumps([secret])
    w.inspect[(CID_GW, "{{json .HostConfig}}")] = json.dumps(dict(HOSTCFG, Binds=[]))
    assert labels(run_audit(w, files(tmp_path, w)["marker"]))[PEER_MOUNTS] is ok
    w = own_world(tmp_path)                                    # the same bind on any other container is never the Gateway's
    w.add(mounts=(secret,))
    assert not labels(run_audit(w, files(tmp_path, w)["marker"]))[PEER_MOUNTS]


@pytest.mark.parametrize("dropped,ok", [(["CAP_NET_ADMIN", "CAP_NET_RAW"], True), (["NET_ADMIN", "NET_RAW"], True),
                                        (["CAP_NET_ADMIN"], False), (["CAP_NET_ADMINX", "CAP_NET_RAW"], False)])
def test_dropped_capabilities_are_read_in_the_spelling_docker_stores(tmp_path, dropped, ok):
    w = World(tmp_path)
    w.inspect[(CID_GW, "{{json .HostConfig.CapDrop}}")] = json.dumps(dropped)
    assert labels(run_gate(w, files(tmp_path, w)))["gateway drops NET_ADMIN and NET_RAW"] is ok


@pytest.mark.parametrize("api,flag,chosen,ok", [
    ("yes", None, False, True), ("yes", "no", False, True), ("no", "yes", True, True), ("no", "yes", False, False), ("no", "no", False, False),
    ("no", None, True, False), ("yes", "no", True, False), ("yes", "yes", False, False), ("no", "no", True, False)])
def test_a_gateway_that_accepts_orders_must_match_the_owners_recorded_choice(tmp_path, api, flag, chosen, ok):
    w = World(tmp_path)
    f = files(tmp_path, w)
    env = [e for e in GOOD_ENV if not e.startswith("READ_ONLY_API")] + [f"READ_ONLY_API={api}"] + ([f"OPS4_TRADING_CAPABLE={flag}"] if flag else [])
    w.inspect[(CID_GW, "{{json .Config.Env}}")] = json.dumps(env)
    choice = tmp_path / "etc" / "gateway-trading-capable"
    if chosen:
        choice.write_text("")
        os.chmod(choice, 0o400)
    res = g.gate(w, **f, owner_uid=UID, trading_capable=str(choice))
    assert res.results["gateway environment is paper, read-only, secondary-session, no blind trading"] is ok
