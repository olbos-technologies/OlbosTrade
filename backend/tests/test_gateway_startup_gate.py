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
PIN = g.compose_pin()
DIGEST = PIN.split("@", 1)[1]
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
            (CID_HOLD, "{{json .HostConfig.RestartPolicy}}"): json.dumps({"Name": "no", "MaximumRetryCount": 0}),
            (CID_HOLD, "{{json .Config.Labels}}"): json.dumps({}), (CID_HOLD, "{{.State.Running}} {{.State.Health.Status}}"): "true healthy",
        }
        self.units, self.crontab, self.timers, self.nft = "ssh.service enabled\nops46-lab.service disabled\n", out("0 3 * * * /x/backup.sh\n"), "", NFT_DOC
        self.docker_ps_fails = self.nft_fails = False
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
    marker = d / "marker"
    marker.write_text("")
    os.chmod(marker, 0o644)
    fp = g.installed_policy_fingerprint(world)
    pol = d / "policy"
    pol.write_text(fp)
    os.chmod(pol, 0o644)
    appr = d / "approval"
    appr.write_text(hashlib.sha256(f"{fp}|{DIGEST}".encode()).hexdigest())
    os.chmod(appr, 0o644)
    return {"marker": str(marker), "approved_policy": str(pol if approved else d / "nopolicy"),
            "start_approval": str(appr if approval else d / "noapproval")}


def labels(res):
    return res.results


def run_audit(w, marker):
    return g.audit(w, marker, owner_uid=UID)


def run_gate(w, f):
    return g.gate(w, **f, owner_uid=UID)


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


def test_every_defect_in_the_inventory_fails_the_audit(tmp_path):
    for mutate, label in [
        (lambda w: setattr(w, "units", "ops46-lab.service enabled\n"), "no ops46/ibkr/gateway systemd unit is enabled"),
        (lambda w: setattr(w, "units", "ibkr-gateway.service enabled-runtime\n"), "no ops46/ibkr/gateway systemd unit is enabled"),
        (lambda w: setattr(w, "crontab", out("@reboot docker start ibkr-gateway\n")), "no gateway/ibkr crontab entry"),
        (lambda w: setattr(w, "crontab", out("*/5 * * * * /opt/olbostrade/deploy/hetzner/ibkr_watchdog.sh\n")), "no gateway/ibkr crontab entry"),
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
    elif what == "units":
        w.units = None
        original = w.__call__
        w.__class__ = type("W", (World,), {"__call__": lambda self, argv: out(rc=1) if argv[:2] == ["systemctl", "list-unit-files"] else original(argv)})
    elif what == "crontab":
        w.crontab = out("", rc=2, stderr="boom")
    else:
        original = w.__call__
        w.__class__ = type("W", (World,), {"__call__": lambda self, argv: out(rc=1) if argv[:2] == ["systemctl", "list-timers"] else original(argv)})
    assert run_audit(w, marker).failed


def test_a_malformed_container_list_fails(tmp_path):
    w = World(tmp_path)
    w.containers = {"NOTANID": "x"}
    assert run_audit(w, files(tmp_path, w)["marker"]).failed


@pytest.mark.parametrize("setup", ["missing", "world_writable", "directory"])
def test_a_missing_or_loose_marker_fails(tmp_path, setup):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    if setup == "missing":
        marker = str(tmp_path / "nope")
    elif setup == "world_writable":
        os.chmod(marker, 0o666)
    else:
        marker = str(tmp_path)
    assert not labels(run_audit(w, marker))["manual-start marker present, root-owned, not group/other writable"]


def test_a_marker_owned_by_someone_else_fails(tmp_path):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    assert not labels(g.audit(w, marker, owner_uid=UID + 1))["manual-start marker present, root-owned, not group/other writable"]


def test_cron_directories_are_scanned(tmp_path, monkeypatch):
    w = World(tmp_path)
    marker = files(tmp_path, w)["marker"]
    d = tmp_path / "cron.d"
    d.mkdir()
    (d / "x").write_text("@reboot root docker start ibkr-gateway\n")
    real = pathlib.Path
    monkeypatch.setattr(g, "Path", lambda p: real(str(d)) if p == "/etc/cron.d" else real(p))
    assert not labels(run_audit(w, marker))["no gateway/ibkr entry in /etc/cron.d"]


# ── the gate ────────────────────────────────────────────────────────────────

def test_with_every_precondition_but_no_approval_the_gate_refuses_and_with_all_of_them_it_would_permit_one_command(tmp_path):
    w = World(tmp_path)
    assert run_gate(w, files(tmp_path, w, approval=False)).failed
    w = World(tmp_path)
    res = run_gate(w, files(tmp_path, w))
    assert not res.failed, res.lines
    assert not any(a[:4] == g.DOCKER + ["start"] for a in w.calls)              # it never runs anything that starts


@pytest.mark.parametrize("name,mutate,label", [
    ("policy drift", lambda w: setattr(w, "nft", {"nftables": NFT_DOC["nftables"] + [{"rule": {"table": "olbos_ibkr_guard", "expr": [{"accept": None}]}}]}),
     "installed policy fingerprint equals the approved fingerprint"),
    ("policy unreadable", lambda w: setattr(w, "nft_fails", True), "installed nft policy readable"),
    ("holder missing", lambda w: w.containers.pop(CID_HOLD), "exactly one idle namespace-holder container"),
    ("holder unhealthy", lambda w: w.inspect.__setitem__((CID_HOLD, "{{.State.Running}} {{.State.Health.Status}}"), "true unhealthy"),
     "namespace holder running and healthy"),
    ("holder stopped", lambda w: w.inspect.__setitem__((CID_HOLD, "{{.State.Running}} {{.State.Health.Status}}"), "false healthy"),
     "namespace holder running and healthy"),
    ("holder restarts", lambda w: w.inspect.__setitem__((CID_HOLD, "{{json .HostConfig.RestartPolicy}}"), json.dumps({"Name": "always"})),
     "namespace holder restart policy is exactly 'no'"),
    ("gateway missing", lambda w: w.containers.pop(CID_GW), "exactly one gateway container, created and not running"),
    ("gateway already running", lambda w: w.inspect.__setitem__((CID_GW, "{{.State.Status}}"), "running"), "gateway container is 'created' (never started)"),
    ("image drift", lambda w: w.inspect.__setitem__((CID_GW, "{{.Config.Image}}"), "ghcr.io/gnzsnz/ib-gateway@sha256:" + "0" * 64),
     "gateway image equals the Compose digest pin"),
    ("tag not digest", lambda w: w.inspect.__setitem__((CID_GW, "{{.Config.Image}}"), "ghcr.io/gnzsnz/ib-gateway:latest"),
     "gateway image equals the Compose digest pin"),
    ("live trading", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Env}}"), json.dumps([e.replace("TRADING_MODE=paper", "TRADING_MODE=live") for e in GOOD_ENV])),
     "gateway environment is paper, read-only, secondary-session, no blind trading"),
    ("primary override", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Env}}"), json.dumps([e.replace("=secondary", "=primaryoverride") for e in GOOD_ENV])),
     "gateway environment is paper, read-only, secondary-session, no blind trading"),
    ("read-only off", lambda w: w.inspect.__setitem__((CID_GW, "{{json .Config.Env}}"), json.dumps([e for e in GOOD_ENV if not e.startswith("READ_ONLY_API")])),
     "gateway environment is paper, read-only, secondary-session, no blind trading"),
    ("restart always on the gateway", lambda w: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.RestartPolicy}}"), json.dumps({"Name": "always"})),
     "startup-bypass audit passes"),
], ids=lambda x: x if isinstance(x, str) and " " in x else "")
def test_every_drift_refuses_the_gate(tmp_path, name, mutate, label):
    w = World(tmp_path)
    f = files(tmp_path, w)                           # approvals were minted for the GOOD state
    mutate(w)
    res = run_gate(w, f)
    assert res.failed and not labels(res)[label], (name, res.lines)


def test_a_missing_marker_or_policy_file_or_approval_each_refuse(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    assert run_gate(w, dict(f, marker=str(tmp_path / "nomarker"))).failed
    assert not labels(run_gate(w, dict(f, approved_policy=str(tmp_path / "x"))))["approved policy fingerprint file present (root-owned)"]
    assert not labels(run_gate(w, dict(f, start_approval=str(tmp_path / "x"))))["root-owned start approval binds this exact policy and image"]


def test_an_approval_minted_for_another_image_or_policy_does_not_permit(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    pathlib.Path(f["start_approval"]).write_text(hashlib.sha256(f"{'0' * 64}|{DIGEST}".encode()).hexdigest())
    assert not labels(run_gate(w, f))["root-owned start approval binds this exact policy and image"]
    pathlib.Path(f["start_approval"]).write_text(hashlib.sha256(f"x|sha256:{'1' * 64}".encode()).hexdigest())
    assert run_gate(w, f).failed


def test_a_group_writable_or_symlinked_approval_is_not_trusted(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    os.chmod(f["start_approval"], 0o664)
    assert run_gate(w, f).failed
    os.chmod(f["start_approval"], 0o644)
    link = tmp_path / "link"
    link.symlink_to(f["start_approval"])
    assert not labels(run_gate(w, dict(f, start_approval=str(link))))["root-owned start approval binds this exact policy and image"]
    assert labels(run_gate(w, f))["root-owned start approval binds this exact policy and image"] is True      # the real file, 0644


def test_the_compose_pin_is_a_digest_and_the_container_is_locked_by_default():
    text = (REPO / "docker-compose.coolify.ibkr.yml").read_text()
    assert PIN and "@sha256:" in PIN and 'restart: "no"' in text


def test_output_contains_only_fixed_labels_no_ids_or_env_values(tmp_path):
    w = World(tmp_path)
    w.inspect[(CID_GW, "{{json .Config.Env}}")] = json.dumps(GOOD_ENV + ["TWS_PASSWORD=sk-super-secret"])
    text = "\n".join(run_gate(w, files(tmp_path, w)).lines)
    for secret in ("sk-super-secret", CID_GW, CID_HOLD, "TWS_USERID"):
        assert secret not in text


def test_the_module_contains_no_way_to_start_or_change_anything():
    import ast
    src = SCRIPT.read_text()
    tree = ast.parse(src)
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert not {s for s in strings if s in ("start", "run", "create", "restart", "update", "stop", "rm", "kill", "exec", "enable", "add", "flush")}
    assert 'add_argument("--execute"' not in src and "args.execute" not in src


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
    assert audit.returncode == 1 and "AUDIT FAILED" in audit.stdout and "[FAIL] manual-start marker present" in audit.stdout
    assert "container #1 restart policy is exactly 'no'" in audit.stdout and "[FAIL] container #1 restart" in audit.stdout
    gate = real("gate")
    assert gate.returncode == 1 and "GATE: REFUSED" in gate.stdout and "docker start" not in gate.stdout


def test_isolated_runtime_the_script_refuses_to_run_as_a_non_root_user(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("this check needs a non-root user")
    res = subprocess.run([sys.executable, str(SCRIPT), "audit"], capture_output=True, text=True, timeout=60)
    assert res.returncode == 2 and "run as root" in res.stderr
