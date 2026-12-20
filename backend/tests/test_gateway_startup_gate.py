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

UID = os.getuid()
CID_GW, CID_HOLD, CID_OTHER = "a" * 12, "b" * 12, "c" * 12
HOLD_FULL = "b" * 64
EP, CMD = ["/bin/sh", "-ec"], ["echo locked"]
PIN = g.compose_pin()
DIGEST = PIN.split("@", 1)[1]
NS_DOC = {"nftables": [{"metainfo": {"v": 1}}, {"table": {"family": "inet", "name": "olbos_ibkr_namespace", "handle": 5}},
                       {"rule": {"family": "inet", "table": "olbos_ibkr_namespace", "chain": "c", "handle": 6, "expr": [{"drop": None}]}}]}
NFT_DOC = {"nftables": [{"metainfo": {"v": 1}}, {"table": {"family": "inet", "name": "olbos_ibkr_guard", "handle": 1}},
                        {"rule": {"family": "inet", "table": "olbos_ibkr_guard", "chain": "c", "handle": 2, "expr": [{"drop": None}]}}]}
GOOD_ENV = [f"{k}={v}" for k, v in g.REQUIRED_ENV.items()] + ["TWS_USERID=x"]


def out(stdout="", rc=0, stderr=""):
    return SimpleNamespace(stdout=stdout, returncode=rc, stderr=stderr)


class World:
    """A scripted host. Override any entry to inject a defect; every command must match the allowlist or the test fails."""
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.containers = {CID_GW: "ibkr-gateway", CID_HOLD: "ibkr-namespace-holder", CID_OTHER: "caddy"}
        self.inspect = {
            (CID_GW, "{{json .HostConfig.RestartPolicy}}"): json.dumps({"Name": "no", "MaximumRetryCount": 0}),
            (CID_GW, "{{json .Config.Labels}}"): json.dumps({"com.docker.compose.project": "ibkr"}),
            (CID_GW, "{{.State.Status}}"): "created", (CID_GW, "{{.Config.Image}}"): PIN, (CID_GW, "{{json .Config.Env}}"): json.dumps(GOOD_ENV),
            (CID_GW, "{{.HostConfig.NetworkMode}}"): f"container:{HOLD_FULL}", (CID_GW, "{{.HostConfig.Privileged}}"): "false",
            (CID_GW, "{{json .HostConfig.CapAdd}}"): "null", (CID_GW, "{{json .HostConfig.CapDrop}}"): json.dumps(["NET_ADMIN", "NET_RAW"]),
            (CID_GW, "{{json .HostConfig.PortBindings}}"): "{}", (CID_GW, "{{json .Config.Entrypoint}}"): json.dumps(EP),
            (CID_GW, "{{json .Config.Cmd}}"): json.dumps(CMD),
            (CID_HOLD, "{{.Config.Image}}"): "alpine:3.20", (CID_HOLD, "{{.Id}}"): HOLD_FULL, (CID_HOLD, "{{.State.Pid}}"): "4242",
            (CID_OTHER, "{{.Config.Image}}"): "caddy:2", (CID_OTHER, "{{json .Config.Labels}}"): "{}",
            (CID_HOLD, "{{json .HostConfig.RestartPolicy}}"): json.dumps({"Name": "no", "MaximumRetryCount": 0}),
            (CID_HOLD, "{{json .Config.Labels}}"): json.dumps({}), (CID_HOLD, "{{.State.Running}} {{.State.Health.Status}}"): "true healthy",
        }
        self.units, self.crontab, self.timers, self.nft = "ssh.service enabled\nops46-lab.service disabled\n", out("0 3 * * * /x/backup.sh\n"), "", NFT_DOC
        self.ns_nft = NS_DOC
        self.docker_ps_fails = self.nft_fails = self.ns_fails = False
        self.calls = []

    def __call__(self, argv):
        assert g.allowed(argv), argv
        self.calls.append(argv)
        if argv[0] == "docker":
            rest = argv[3:]
            if rest[0] == "ps":
                return out(rc=1) if self.docker_ps_fails else out("".join(f"{c} {n}\n" for c, n in self.containers.items()))
            key = (rest[3], rest[2])
            return out(self.inspect[key]) if key in self.inspect else out(rc=1)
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
    appr.write_text(g.approval_value(host, ns, DIGEST, g.command_digest(EP, CMD)))
    os.chmod(appr, 0o644)
    return {"marker": str(marker), "approved_policy": str(pol if approved else d / "nopolicy"),
            "start_approval": str(appr if approval else d / "noapproval"), "cron_dirs": (), "crontab_file": str(d / "no-crontab")}


def labels(res):
    return res.results


def run_audit(w, marker, **kw):
    return g.audit(w, marker, owner_uid=UID, cron_dirs=kw.get("cron_dirs", ()), crontab_file=kw.get("crontab_file", str(pathlib.Path(marker).parent / "none")))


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
    g.DOCKER + ["inspect", "-f", "{{json .Config}}", CID_GW], g.DOCKER + ["inspect", "-f", "{{.State.Status}}", "NOTHEX"],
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
    result = run_gate(w, f)
    monkeypatch.setattr(g, "gate", lambda: result)
    assert g.main(["gate"]) == 1
    printed = capsys.readouterr().out
    assert "GATE: REFUSED" in printed and "docker start" not in printed


def test_main_audit_says_it_is_not_an_all_clear(tmp_path, monkeypatch, capsys):
    w = World(tmp_path)
    f = files(tmp_path, w)
    monkeypatch.setattr(g.os, "geteuid", lambda: 0)
    result = run_audit(w, f["marker"])
    monkeypatch.setattr(g, "audit", lambda: result)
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
     "root-owned start approval binds the policies, image digest and command"),
    ("different entrypoint", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Entrypoint}}"), json.dumps(["/home/ibgateway/scripts/run.sh"])),
     "root-owned start approval binds the policies, image digest and command"),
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
    assert not labels(run_gate(w, dict(f, start_approval=str(tmp_path / "x"))))["root-owned start approval binds the policies, image digest and command"]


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
    for wrong in (g.approval_value("0" * 64, ns, DIGEST, cmd), g.approval_value(host, "0" * 64, DIGEST, cmd),
                  g.approval_value(host, ns, "sha256:" + "1" * 64, cmd), g.approval_value(host, ns, DIGEST, "2" * 64), "junk"):
        pathlib.Path(f["start_approval"]).write_text(wrong)
        assert not labels(run_gate(w, f))["root-owned start approval binds the policies, image digest and command"]


def test_a_group_writable_or_symlinked_approval_is_not_trusted(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    key = "root-owned start approval binds the policies, image digest and command"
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
        assert not result.results["root-owned start approval binds the policies, image digest and command"]
    assert sum(call[-2:] == list(reversed(key)) for call in w.calls) == 1
