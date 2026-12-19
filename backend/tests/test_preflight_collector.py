"""deploy/hetzner/preflight_collector.py — read-only, paste-safe, and honest about the real `ss` shapes.

The collector is run once on the live Hetzner host to close blocking items 3 and 7 of the cutover sheet. Its
whole value is that it changes nothing and prints nothing sensitive, so those two properties are what is tested:
every command it can run goes through an allowlist, the only code it executes in the backend container issues
GET requests, and a report built from fixtures full of fake secrets, ids and symbols contains none of them.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import pathlib
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
PATH = REPO / "deploy" / "hetzner" / "preflight_collector.py"
spec = importlib.util.spec_from_file_location("preflight_collector", PATH)
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)

SECRET, ACCOUNT, SYMBOL, ORDER_ID = "sk-test-do-not-print", "DU1234567", "ZZQX", 424242


# ── 1. it can only run read-only commands ───────────────────────────────────

@pytest.mark.parametrize("argv", [
    ["docker", "ps", "-a", "--format", "{{.Names}} {{.State}}"],
    ["docker", "inspect", "-f", "{{.State.Pid}}", "ibkr-gateway"],
    ["docker", "logs", "--since", "24h", "ibkr-gateway"],
    ["docker", "network", "inspect", "-f", "{{range .Containers}}{{.Name}} {{end}}", "docker_default"],
    ["docker", "compose", "-f", "/opt/olbostrade/docker-compose.hetzner.yml", "--env-file", "/x", "config", "--services"],
    ["docker", "exec", "-i", "olbostrade-backend", "python3", "-"],
    ["docker", "exec", "ibkr-gateway", "sh", "-c", pc.LISTENER_CHECK],
    ["nsenter", "-t", "4242", "-n", "ss", "-Htlnp", "sport = :4002"],
    ["crontab", "-l"], ["systemctl", "list-timers", "--all", "--no-legend"], ["who"],
])
def test_the_commands_the_collector_uses_are_allowed(argv):
    assert pc.allowed(argv)


@pytest.mark.parametrize("argv", [
    ["docker", "stop", "ibkr-gateway"], ["docker", "start", "ibkr-gateway"], ["docker", "restart", "ibkr-gateway"],
    ["docker", "rm", "-f", "ibkr-gateway"], ["docker", "kill", "ibkr-gateway"], ["docker", "update", "--restart=no", "ibkr-gateway"],
    ["docker", "run", "alpine"], ["docker", "cp", "ibkr-gateway:/x", "/tmp"], ["docker", "rename", "a", "b"], ["docker", "pause", "a"],
    ["docker", "volume", "prune"], ["docker", "compose", "up", "-d"], ["docker", "compose", "stop", "backend"],
    ["docker", "inspect", "--restart", "stop", "x"],
    ["docker", "exec", "olbostrade-backend", "sh", "-c", "kill 1"], ["docker", "exec", "-i", "olbostrade-backend", "sh"],
    ["docker", "exec", "ibkr-gateway", "sh", "-c", "pkill java"],
    ["nsenter", "-t", "1", "-n", "sh"], ["nsenter", "-t", "x", "-n", "ss"], ["nsenter", "-t", "1", "-m", "ss", "-t"],
    ["crontab", "-e"], ["crontab", "-r"], ["crontab", "-"], ["systemctl", "restart", "cron"], ["systemctl", "stop", "x"],
    ["rm", "-rf", "/"], ["scp", "a", "b"], ["python3", "-c", "1"], ["curl", "http://x"], [],
])
def test_nothing_that_changes_state_can_run(argv):
    assert not pc.allowed(argv)


def test_a_denied_command_raises_before_it_is_executed():
    with pytest.raises(PermissionError):
        pc._run(["docker", "stop", "ibkr-gateway"])


def test_the_source_has_no_write_paths_and_the_in_container_probe_only_issues_gets():
    tree = ast.parse(PATH.read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    names = {ast.unparse(c.func) for c in calls}
    for forbidden in ("shutil.rmtree", "os.remove", "os.unlink", "os.rename", "os.chmod", "os.system", "shutil.copy", "shutil.move"):
        assert forbidden not in names, forbidden
    for call in calls:                                           # no file is ever opened for writing
        if ast.unparse(call.func) == "open" and len(call.args) > 1:
            assert "w" not in ast.literal_eval(call.args[1]) and "a" not in ast.literal_eval(call.args[1])
    runners = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and any(
        ast.unparse(c.func) == "subprocess.run" for c in ast.walk(n) if isinstance(c, ast.Call))]
    assert [f.name for f in runners] == ["_run"], "subprocess.run must only be reachable through the allowlist"
    probe = pc.BACKEND_PROBE
    assert 'method="GET"' in probe and "POST" not in probe and "PUT" not in probe and "DELETE" not in probe and "PATCH" not in probe
    assert "print(json.dumps(out))" in probe and "print(body" not in probe


def test_it_refuses_to_run_on_the_manual_start_host_or_without_root(tmp_path, monkeypatch, capsys):
    marker = tmp_path / "gateway-manual-start"
    marker.write_text("")
    monkeypatch.setattr(pc, "MARKER", str(marker))
    assert pc.main() == 2 and "Contabo" in capsys.readouterr().err
    monkeypatch.setattr(pc, "MARKER", str(tmp_path / "absent"))
    monkeypatch.setattr(pc.os, "geteuid", lambda: 1000)
    assert pc.main() == 2 and "root" in capsys.readouterr().err


# ── 2. the parsing the cutover sheet depends on, on the shapes actually observed ──

@pytest.mark.parametrize("peer,expected", [
    ("[::ffff:8.17.22.31]:4001", "8.17.22.31"),       # observed on the live Hetzner gateway, 2026-12-19
    ("8.17.22.31:4000", "8.17.22.31"),
    ("[::ffff:127.0.0.1]:37776", "127.0.0.1"),
    ("[2001:db8::1]:4001", "2001:db8::1"),
])
def test_peer_normalisation_matches_the_sheets_d2_script(peer, expected):
    assert pc.normalise_peer(peer) == expected


def test_the_established_and_listener_parsers_read_the_real_format():
    est = ('0 0 [::ffff:172.18.0.5]:51000 [::ffff:8.17.22.31]:4001 users:(("java",pid=77,fd=9))\n'
           '0 0 172.18.0.5:51002 8.17.22.31:4000 users:(("java",pid=77,fd=10))\n'
           '0 0 172.18.0.5:51004 8.17.22.31:4000\n\n')
    rows = pc.parse_established(est)
    assert rows == [{"ip": "8.17.22.31", "port": "4001", "owner": "java"},
                    {"ip": "8.17.22.31", "port": "4000", "owner": "java"},
                    {"ip": "8.17.22.31", "port": "4000", "owner": None}]
    assert pc.parse_listener('LISTEN 0 50 *:4002 *:* users:(("java",pid=77,fd=1))\nLISTEN 0 5 0.0.0.0:4004 0.0.0.0:*\n') == ["java", None]


def test_the_open_orders_summary_keeps_shapes_and_drops_everything_identifying():
    body = {"available": True, "source": "refreshed", "unprotected_is_reliable": True, "positions_without_stop": [], "orders": [
        {"symbol": SYMBOL, "action": "SELL", "order_type": "STP", "quantity": 5.0, "remaining": 5.0, "stop_price": 9.5, "limit_price": None,
         "tif": "GTC", "status": "PreSubmitted", "order_id": ORDER_ID, "perm_id": 9, "account": ACCOUNT, "client_id": 2}]}
    out = pc.summarise_open_orders(body)
    text = json.dumps(out)
    assert out["statuses"] == {"PreSubmitted": 1} and out["order_types"] == {"STP": 1}
    assert out["fields_missing_or_empty"] == {}                           # a null limit price is not "missing"
    assert out["identifier_fields_present_in_payload_never_printed"] == ["account", "client_id", "order_id", "perm_id"]
    for leaked in (SYMBOL, ACCOUNT, str(ORDER_ID)):
        assert leaked not in text
    body["orders"][0]["stop_price"] = None
    assert pc.summarise_open_orders(body)["fields_missing_or_empty"] == {"stop_price": 1}


# ── 3. a whole run against a scripted stack ────────────────────────────────

class Stack:
    """Scripted answers; every call is checked against the allowlist and recorded."""

    def __init__(self, **over):
        self.calls, self.over = [], over

    def __call__(self, argv, stdin=None):
        assert pc.allowed(argv), argv
        self.calls.append(argv)
        o = self.over
        text = " ".join(argv)
        out, rc = "", 0
        if argv[:2] == ["docker", "ps"]:
            out = o.get("ps", "olbostrade-backend running\nolbostrade-db running\nibkr-gateway running\nolbostrade-frontend running\nolbostrade-caddy running\n")
        elif argv[:2] == ["docker", "compose"]:
            out = o.get("services", "backend\nfrontend\ncaddy\nolbostrade-db\n")
        elif "NetworkSettings.Ports" in text:
            out = o.get("ports", '{"8000/tcp":null}')
        elif "NetworkSettings.Networks" in text:
            out = "docker_default "
        elif argv[:3] == ["docker", "network", "inspect"]:
            out = o.get("members", "olbostrade-backend olbostrade-db ibkr-gateway ")
        elif "RestartPolicy" in text:
            out = o.get("policy", '{"Name":"unless-stopped","MaximumRetryCount":0}')
        elif argv[0] == "crontab":
            out = o.get("cron", "*/5 * * * * /opt/olbostrade/deploy/hetzner/ibkr_watchdog.sh >> /var/log/x 2>&1\n10 6 * * * /opt/olbostrade/deploy/hetzner/backup_db.sh\n")
        elif argv[0] == "systemctl":
            out = o.get("timers", "Sat 2026-12-19 apt-daily.timer apt-daily.service\n")
        elif argv[:3] == ["docker", "exec", "-i"]:
            out = o.get("probe", json.dumps(PROBE_OK))
        elif "State.Pid" in text:
            out = o.get("pid", "4242")
        elif argv[0] == "nsenter" and "sport = :4002" in text:
            out = o.get("listen", 'LISTEN 0 50 *:4002 *:* users:(("java",pid=77,fd=1))')
        elif argv[0] == "nsenter":
            out = o.get("est", '0 0 [::ffff:172.18.0.5]:51000 [::ffff:8.17.22.31]:4001 users:(("java",pid=77,fd=9))')
        elif argv[:2] == ["docker", "exec"]:
            rc = o.get("listener_rc", 0)
        elif argv[:2] == ["docker", "logs"]:
            out = o.get("logs", "IBC: Login has completed\n")
        elif argv[0] == "who":
            out = "root pts/0 2026-12-19 21:00 (203.0.113.9)\n"
        return subprocess.CompletedProcess(argv, rc, out, "")


ORDER = {"symbol": SYMBOL, "action": "SELL", "order_type": "STP", "quantity": 5.0, "remaining": 5.0, "stop_price": 9.5,
         "limit_price": None, "tif": "GTC", "status": "PreSubmitted", "order_id": ORDER_ID, "perm_id": 9, "account": ACCOUNT}
PROBE_OK = {
    "health": {"status": 200, "body": {"status": "ok"}},
    "open_orders": {"status": 200, "body": {"available": True, "source": "refreshed", "unprotected_is_reliable": True,
                                            "positions_without_stop": [], "orders": [ORDER]}},
    "execution_mode": {"status": 200, "body": {"mode": "autopilot"}},
    "kill_switch": {"status": 200, "body": {"engaged": False}},
    "pending": {"status": 200, "body": {"count": 0}},
}


def _collect(stack, tmp_path, monkeypatch, expected_ips="8.17.22.31\n"):
    monkeypatch.setattr(pc, "WORK", str(tmp_path))
    if expected_ips is not None:
        (tmp_path / "expected-broker-ips.txt").write_text(expected_ips)
    return pc.collect(run=stack, which=lambda tool: "/usr/bin/" + tool)


def _levels(report):
    return {(line.split()[1], line.split()[0]) for line in report.lines}


def test_a_healthy_stack_passes_every_check_and_the_report_is_paste_safe(tmp_path, monkeypatch):
    stack = Stack()
    report = _collect(stack, tmp_path, monkeypatch)
    assert report.counts["FAIL"] == 0 and report.counts["PASS"] >= 18, "\n".join(report.lines)
    text = "\n".join(report.lines)
    for leaked in (SECRET, ACCOUNT, SYMBOL, str(ORDER_ID), "203.0.113.9"):
        assert leaked not in text, leaked
    assert "8.17.22.31" in text                                   # the broker address is an INFO fact, not a secret
    assert not any(c[:2] in (["docker", "stop"], ["docker", "start"]) for c in stack.calls)
    assert len(stack.calls) > 10                                  # it really did look at the stack


def test_it_flags_each_way_the_sheets_assumptions_could_be_wrong(tmp_path, monkeypatch):
    cases = {
        "docker not answering": ({"ps": ""}, "C01", "FAIL"),
        "no frontend container": ({"ps": "olbostrade-backend running\nolbostrade-db running\nibkr-gateway running\nolbostrade-caddy running\n"}, "C01", "FAIL"),
        "a service the sheet stops is missing": ({"services": "backend\nfrontend\n"}, "C02", "FAIL"),
        "a published backend port": ({"ports": '{"8000/tcp":[{"HostIp":"0.0.0.0","HostPort":"8000"}]}'}, "C03", "FAIL"),
        "a stranger on the network": ({"members": "olbostrade-backend olbostrade-db ibkr-gateway agent-x "}, "C03", "WARN"),
        "an unexpected restart-policy shape": ({"policy": '{"Name":"no"}'}, "C04", "FAIL"),
        "a gateway timer": ({"timers": "Sat ibkr-restart.timer ibkr-restart.service\n"}, "C05", "FAIL"),
        "a 401 from a keyed route": ({"probe": json.dumps({**PROBE_OK, "open_orders": {"status": 401, "body": None}})}, "C06", "FAIL"),
        "a status outside the resting set": ({"probe": json.dumps({**PROBE_OK, "open_orders": {"status": 200, "body": {
            "orders": [{**ORDER, "status": "Cancelled"}]}}})}, "C06", "FAIL"),
        "a trailing stop": ({"probe": json.dumps({**PROBE_OK, "open_orders": {"status": 200, "body": {
            "orders": [{**ORDER, "order_type": "TRAIL"}]}}})}, "C06", "FAIL"),
        "port 4002 owned by the forwarder": ({"listen": 'LISTEN 0 50 *:4002 *:* users:(("socat",pid=5,fd=1))'}, "C07", "FAIL"),
        "no established session": ({"est": ""}, "C07", "FAIL"),
        "a session to an unlisted address": ({"est": '0 0 [::ffff:172.18.0.5]:51000 [::ffff:203.0.113.9]:4001 users:(("java",pid=77,fd=9))'}, "C07", "FAIL"),
        "no login in the last day": ({"logs": "nothing\n"}, "C08", "WARN"),
    }
    for label, (over, cid, level) in cases.items():
        report = _collect(Stack(**over), tmp_path, monkeypatch)
        assert (cid, f"[{level}]") in _levels(report), (label, "\n".join(report.lines))


def test_a_missing_verified_address_list_is_a_warning_with_instructions(tmp_path, monkeypatch):
    report = _collect(Stack(), tmp_path, monkeypatch, expected_ips=None)
    assert ("C07", "[WARN]") in _levels(report)
    assert any("expected-broker-ips.txt does not exist yet" in line for line in report.lines)


def test_main_prints_a_summary_and_an_exit_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pc, "MARKER", str(tmp_path / "absent"))
    monkeypatch.setattr(pc.os, "geteuid", lambda: 0)
    monkeypatch.setattr(pc, "WORK", str(tmp_path))
    (tmp_path / "expected-broker-ips.txt").write_text("8.17.22.31\n")
    real = pc.collect
    monkeypatch.setattr(pc, "collect", lambda: real(run=Stack(), which=lambda t: "/usr/bin/" + t))
    assert pc.main() == 0
    out = capsys.readouterr().out
    assert "SUMMARY pass=" in out and "fail=0" in out and "Nothing was changed" in out
    monkeypatch.setattr(pc, "collect", lambda: real(run=Stack(ps=""), which=lambda t: "/usr/bin/" + t))
    assert pc.main() == 1


def test_the_cutover_sheet_points_at_the_collector_for_items_3_and_7():
    sheet = (REPO / "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md").read_text()
    assert sheet.count("deploy/hetzner/preflight_collector.py") == 1
    assert "paste-safe" in sheet and "C07" in sheet and "Hetzner only" in sheet
    assert PATH.exists() and PATH.read_text().startswith("#!/usr/bin/env python3")
