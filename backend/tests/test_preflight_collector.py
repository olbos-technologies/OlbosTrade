"""deploy/hetzner/preflight_collector.py — read-only, exact-template, fail-closed, redacted.

The collector is run once on the live Hetzner host to gather evidence for blocking items 3 and 7 of the cutover
sheet. Its whole value is that it changes nothing, trusts nothing it reads, and prints nothing sensitive, so those
properties are what is tested: every command goes through EXACT argv templates (no extra flags, no `ss -K`, stdin only
for the one immutable probe), the probe uses a no-proxy no-redirect GET opener and summarises inside the container,
every check fails closed on failed/empty/malformed reads (including timeouts), and a report built from fixtures full of
sentinel secrets/ids/symbols/names contains none of them.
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

D = pc.DOCKER
SENTINELS = ["sk-test-do-not-print", "DU1234567", "ZZQX", "424242", "secret-net-name", "secret-container-name", "SENTINEL_STATUS"]
APP = pc.APP_DIR


# ── 1. exact templates ──────────────────────────────────────────────────────

@pytest.mark.parametrize("argv", [
    D + ["ps", "-a", "--format", pc.PS_FORMAT],
    D + ["inspect", "-f", "{{.State.Pid}}", "ibkr-gateway"],
    D + ["inspect", "-f", "{{json .HostConfig.RestartPolicy}}", "ibkr-gateway"],
    D + ["inspect", "-f", "{{json .NetworkSettings.Ports}}", "olbostrade-backend"],
    D + ["logs", "--since", "24h", "ibkr-gateway"],
    D + ["network", "inspect", "-f", pc.NET_FORMAT, "docker_default"],
    D + ["compose", "-f", f"{APP}/docker-compose.hetzner.yml", "--env-file", f"{APP}/backend/.env.prod", "config", "--services"],
    D + ["exec", "ibkr-gateway", "sh", "-c", pc.LISTENER_CHECK],
    ["nsenter", "-t", "4242", "-n"] + pc.SS_LISTEN,
    ["nsenter", "-t", "4242", "-n"] + pc.SS_ESTABLISHED,
    ["crontab", "-l"], ["systemctl", "list-timers", "--all", "--no-legend"], ["who"], ["ip", "-4", "-o", "addr", "show"],
])
def test_the_exact_commands_the_collector_uses_are_allowed(argv):
    assert pc.allowed(argv)


def test_the_probe_is_allowed_only_with_its_exact_stdin():
    argv = D + ["exec", "-i", "olbostrade-backend", "python3", "-"]
    assert pc.allowed(argv, pc.BACKEND_PROBE)
    assert not pc.allowed(argv)                                   # no stdin
    assert not pc.allowed(argv, pc.BACKEND_PROBE + "\n")          # any change at all
    assert not pc.allowed(argv, "import os; os.system('kill 1')")


@pytest.mark.parametrize("argv", [
    ["docker", "ps", "-a", "--format", pc.PS_FORMAT],                                 # unpinned docker (no --host)
    ["docker", "--host", "tcp://evil:2375", "ps", "-a", "--format", pc.PS_FORMAT],     # another daemon
    D + ["stop", "ibkr-gateway"], D + ["rm", "-f", "ibkr-gateway"], D + ["kill", "ibkr-gateway"], D + ["run", "alpine"],
    D + ["update", "--restart=no", "ibkr-gateway"], D + ["cp", "ibkr-gateway:/x", "/tmp"], D + ["volume", "prune"],
    D + ["compose", "up", "-d"], D + ["compose", "stop", "backend"],
    D + ["compose", "-f", f"{APP}/docker-compose.hetzner.yml", "--env-file", f"{APP}/backend/.env.prod", "config", "--services", "--no-env-resolution"],
    D + ["compose", "-f", "/tmp/evil.yml", "--env-file", f"{APP}/backend/.env.prod", "config", "--services"],
    D + ["ps", "-a", "--format", "{{.Names}} {{.State}}", "--filter", "x"],
    D + ["inspect", "-f", "{{json .Config.Env}}", "olbostrade-backend"],                # would dump the environment
    D + ["inspect", "-f", "{{.State.Pid}}", "olbostrade-db"],                           # container outside the template
    D + ["logs", "--since", "24h", "-f", "ibkr-gateway"], D + ["logs", "--since", "1000h", "ibkr-gateway"],
    D + ["exec", "olbostrade-backend", "sh", "-c", "kill 1"], D + ["exec", "-i", "olbostrade-backend", "sh"],
    D + ["exec", "ibkr-gateway", "sh", "-c", "pkill java"],
    D + ["network", "inspect", "-f", pc.NET_FORMAT, "bad name; rm -rf /"],
    # the socket-kill and shell-injection shapes Codex named
    ["nsenter", "-t", "4242", "-n", "ss", "-K"], ["nsenter", "-t", "4242", "-n", "ss", "-Htlnp", "sport = :4002", "-K"],
    ["nsenter", "-t", "4242", "-n", "ss", "--kill"], ["nsenter", "-t", "4242", "-n", "ss", "-Htlnp"],
    ["nsenter", "-t", "1", "-n", "sh"], ["nsenter", "-t", "x", "-n"] + pc.SS_LISTEN, ["nsenter", "-t", "0", "-n"] + pc.SS_LISTEN,
    ["nsenter", "-t", "4242", "-m"] + pc.SS_LISTEN, ["ss", "-K"], ["ss", "-Htlnp", "sport = :4002"],
    ["crontab", "-e"], ["crontab", "-r"], ["crontab", "-"], ["systemctl", "restart", "cron"], ["who", "-a"],
    ["rm", "-rf", "/"], ["scp", "a", "b"], ["python3", "-c", "1"], ["curl", "http://x"], [],
])
def test_nothing_outside_the_templates_can_run(argv):
    assert not pc.allowed(argv)


def test_stdin_is_refused_everywhere_except_the_probe():
    for argv in (["crontab", "-l"], D + ["ps", "-a", "--format", pc.PS_FORMAT], ["nsenter", "-t", "42", "-n"] + pc.SS_LISTEN):
        assert not pc.allowed(argv, "x")


def test_a_denied_command_raises_before_it_is_executed(monkeypatch):
    monkeypatch.setattr(pc.subprocess, "run", lambda *a, **k: pytest.fail("executed"))
    with pytest.raises(PermissionError):
        pc._run(D + ["stop", "ibkr-gateway"])


def test_subprocesses_get_a_fixed_environment_and_timeouts_become_failed_reads(monkeypatch):
    seen = {}
    def boom(argv, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(argv, 60)
    monkeypatch.setattr(pc.subprocess, "run", boom)
    res = pc._run(["who"])
    assert res.returncode != 0 and res.stdout == "" and res.stderr == ""      # the exception text is never carried
    assert seen["env"] == pc.SAFE_ENV and "DOCKER_HOST" not in seen["env"] and not any("PROXY" in k.upper() for k in seen["env"])
    assert seen["timeout"] == 60


def test_the_source_has_no_write_paths_and_one_runner():
    tree = ast.parse(PATH.read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    names = {ast.unparse(c.func) for c in calls}
    for forbidden in ("shutil.rmtree", "os.remove", "os.unlink", "os.rename", "os.chmod", "os.system", "shutil.copy", "shutil.move"):
        assert forbidden not in names, forbidden
    for call in calls:
        if ast.unparse(call.func) == "open" and len(call.args) > 1:
            assert "w" not in ast.literal_eval(call.args[1]) and "a" not in ast.literal_eval(call.args[1])
    runners = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and any(
        ast.unparse(c.func) == "subprocess.run" for c in ast.walk(n) if isinstance(c, ast.Call))]
    assert [f.name for f in runners] == ["_run"], "subprocess.run must only be reachable through the allowlist"
    assert "environ.get(\"CUTOVER_MARKER" not in PATH.read_text() and 'MARKER = "/etc/olbos/gateway-manual-start"' in PATH.read_text()


# ── 2. the in-container probe ───────────────────────────────────────────────

def test_the_probe_is_get_only_with_no_proxy_no_redirects_and_a_bounded_read():
    p = pc.BACKEND_PROBE
    assert 'method="GET"' in p
    for verb in ("POST", "PUT", "DELETE", "PATCH"):
        assert verb not in p
    assert "ProxyHandler({})" in p and "NoRedirect" in p and "return None" in p
    assert "r.read(LIMIT + 1)" in p and "LIMIT = 2000000" in p
    assert "timeout=15" in p
    assert "print(json.dumps(out))" in p and "print(body" not in p and "print(raw" not in p
    ast.parse(p)


def _run_probe(responses):
    """Execute the probe's own code against fake HTTP responses, and return what it prints."""
    import io, contextlib, urllib.request, urllib.error
    class Resp:
        def __init__(self, status, body, url): self.status, self._b, self._u = status, body, url
        def geturl(self): return self._u
        def read(self, n=-1): return self._b if n < 0 else self._b[:n]
        def __enter__(self): return self
        def __exit__(self, *a): return False
    class Opener:
        def open(self, req, timeout=None):
            assert req.get_method() == "GET" and timeout == 15
            path = req.full_url.removeprefix("http://127.0.0.1:8000")
            r = responses[path]
            if isinstance(r, Exception):
                raise r
            return Resp(*r) if len(r) == 3 else Resp(r[0], r[1], req.full_url)
    ns = {}
    real = urllib.request.build_opener
    urllib.request.build_opener = lambda *a, **k: Opener()
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            exec(compile(pc.BACKEND_PROBE, "probe", "exec"), ns)
    finally:
        urllib.request.build_opener = real
    return buf.getvalue()


def _order(**kw):
    o = {"symbol": "ZZQX", "action": "SELL", "order_type": "STP", "quantity": 5, "remaining": 5, "status": "PreSubmitted",
         "stop_price": 9.5, "account": "DU1234567", "order_id": 424242}
    o.update(kw)
    return o


def _good_responses(orders=None, **over):
    orders = [_order()] if orders is None else orders
    r = {
        "/health": (200, b'{"status":"ok","broker_connected":true,"account":"DU1234567"}'),
        "/api/portfolio/open-orders": (200, json.dumps({
            "available": True, "source": "refreshed", "unprotected_is_reliable": True, "order_count": len(orders),
            "protective_order_count": len(orders), "open_position_count": 1, "positions_without_stop": [], "orders": orders}).encode()),
        "/api/trade-desk/execution-mode": (200, b'{"mode":"manual","persistence":"sk-test-do-not-print"}'),
        "/api/trade-desk/kill-switch": (200, b'{"engaged":false,"reason":"SENTINEL_STATUS"}'),
        "/api/trade-desk/pending": (200, b'{"count":0,"items":[{"symbol":"ZZQX"}]}'),
    }
    r.update(over)
    return r


def test_the_probe_output_contains_no_raw_payload_values():
    out = _run_probe(_good_responses())
    for s in SENTINELS:
        assert s not in out
    data = pc.validate_probe(out)
    assert data is not None and data["open_orders"]["summary"]["order_count"] == 1
    assert data["open_orders"]["summary"]["statuses"] == {"PreSubmitted": 1}


def test_the_probe_does_not_follow_a_redirect_and_does_not_leak_through_it():
    import urllib.error
    resp = _good_responses(**{"/api/portfolio/open-orders": urllib.error.HTTPError("u", 302, "x", {}, None)})
    out = pc.validate_probe(_run_probe(resp))
    assert out["open_orders"] == {"status": 302, "summary": None}
    # and a response whose final URL left the base is rejected
    out = pc.validate_probe(_run_probe(_good_responses(**{"/health": (200, b"{}", "http://evil.example/")})))
    assert out["health"] == {"status": -3, "summary": None}


def test_an_oversized_body_and_a_network_error_are_failures_not_data():
    out = pc.validate_probe(_run_probe(_good_responses(**{"/health": (200, b"x" * 2_000_001)})))
    assert out["health"]["status"] == -2
    out = pc.validate_probe(_run_probe(_good_responses(**{"/health": OSError("sk-test-do-not-print")})))
    assert out["health"] == {"status": -1, "summary": None}


def test_unknown_statuses_and_types_are_counted_never_echoed():
    out = _run_probe(_good_responses([_order(status="SENTINEL_STATUS", order_type="ZZQX"), _order()]))
    assert "SENTINEL_STATUS" not in out and "ZZQX" not in out
    s = pc.validate_probe(out)["open_orders"]["summary"]
    assert s["statuses_unknown"] == 1 and s["types_unknown"] == 1


# ── 3. validation of the probe's output on the host ─────────────────────────

def _valid_probe_json(**over):
    data = pc.validate_probe(_run_probe(_good_responses()))
    out = json.loads(json.dumps(data))
    out.update(over)
    return json.dumps(out)


@pytest.mark.parametrize("mutate", [
    lambda d: d.pop("kill_switch"),                                                       # missing route
    lambda d: d.update(extra={"status": 200, "summary": {}}),                              # extra route
    lambda d: d.__setitem__("pending", {"status": 200, "summary": {"count": 0, "x": 1}}),  # extra key
    lambda d: d.__setitem__("health", {"status": 200, "summary": None}),                   # 200 without a summary
    lambda d: d.__setitem__("health", {"status": 500, "summary": {"status_ok": True, "broker_connected": True}}),
    lambda d: d.__setitem__("open_orders", {"status": 200, "summary": {}}),                # the empty-object acceptance
    lambda d: d.__setitem__("execution_mode", {"status": 200, "summary": {"mode": "SENTINEL_STATUS"}}),
    lambda d: d["open_orders"]["summary"].__setitem__("order_count", "1"),
])
def test_a_malformed_or_partial_probe_result_is_rejected(mutate):
    data = json.loads(_valid_probe_json())
    mutate(data)
    assert pc.validate_probe(json.dumps(data)) is None


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", "{}"])
def test_garbage_probe_output_is_rejected(text):
    assert pc.validate_probe(text) is None


# ── 4. parsing against the real `ss` shapes ─────────────────────────────────

@pytest.mark.parametrize("peer,ip", [("[::ffff:8.17.22.31]:4001", "8.17.22.31"), ("8.17.22.31:4000", "8.17.22.31"),
                                     ("[::ffff:64.190.197.40]:4001", "64.190.197.40")])
def test_normalise_peer(peer, ip):
    assert pc.normalise_peer(peer) == ip


def test_established_parsing_validates_addresses_and_owners():
    text = ('0 0 172.18.0.2:41732 [::ffff:8.17.22.31]:4001 users:(("java",pid=77,fd=88))\n'
            '0 0 172.18.0.2:41733 SENTINEL_STATUS:4000 users:(("java",pid=77,fd=89))\n'
            '0 0 172.18.0.2:1 8.17.22.31:4000 users:(("zzqx-binary",pid=1,fd=2))\n')
    rows, dropped = pc.parse_established(text)
    assert rows == [{"ip": "8.17.22.31", "port": 4001, "owner": "java"}, {"ip": "8.17.22.31", "port": 4000, "owner": "other"}]
    assert dropped == 1                                           # the unparsable peer is counted, not hidden


def test_listener_owners_are_a_fixed_vocabulary():
    text = 'LISTEN 0 5 0.0.0.0:4002 0.0.0.0:* users:(("socat",pid=9,fd=5))\nLISTEN 0 5 127.0.0.1:4002 *:* users:(("zzqx",pid=1,fd=1))\n'
    assert pc.parse_listener(text) == ["socat", "other"]


# ── 5. the checks fail closed against a fake host ───────────────────────────

class FakeHost:
    """Answers every allowed template; individual answers can be replaced, failed, or made to time out."""
    def __init__(self, probe=None):
        self.over, self.calls = {}, []
        self.probe = probe or _valid_probe_json()

    def default(self, argv, stdin):
        a = argv
        ok = lambda out="": subprocess.CompletedProcess(argv, 0, out, "")
        if a[0] == "ip":
            return ok("2: eth0    inet 46.224.0.213/32 scope global eth0\n")
        if a[0] == "who":
            return ok("root pts/0 2026-12-19 10:00 (1.2.3.4)\n")
        if a[0] == "crontab":
            return ok("*/5 * * * * /opt/olbostrade/deploy/hetzner/ibkr_watchdog.sh\n0 3 * * * /opt/olbostrade/deploy/hetzner/backup_db.sh\n")
        if a[0] == "systemctl":
            return ok("n/a n/a Sat 2026-12-19 00:00:00 UTC 3h left apt-daily.timer apt-daily.service\n")
        if a[0] == "nsenter":
            if a[-1] == pc.SS_LISTEN[-1]:
                return ok('LISTEN 0 5 0.0.0.0:4002 0.0.0.0:* users:(("java",pid=77,fd=5))\n')
            return ok('0 0 172.18.0.2:41732 [::ffff:8.17.22.31]:4001 users:(("java",pid=77,fd=88))\n')
        sub = a[3:]
        if sub[0] == "ps":
            return ok("olbostrade-backend running\nolbostrade-db running\nibkr-gateway running\nolbostrade-frontend-1 running\ncaddy-1 running\n")
        if sub[0] == "compose":
            return ok("backend\nfrontend\ncaddy\nolbostrade-db\n")
        if sub[:2] == ["inspect", "-f"]:
            return ok({"{{json .NetworkSettings.Ports}}": "{}", "{{json .HostConfig.RestartPolicy}}": '{"Name":"unless-stopped","MaximumRetryCount":0}',
                       "{{.State.Pid}}": "4242\n"}.get(sub[2], "net1 ")
                      )
        if sub[0] == "network":
            return ok("olbostrade-backend olbostrade-db ibkr-gateway ")
        if sub[0] == "logs":
            return ok("Login has completed\n")
        if sub[0] == "exec" and "-i" in sub:
            return ok(self.probe)
        if sub[0] == "exec":
            return ok()
        raise AssertionError(argv)

    def __call__(self, argv, stdin=None):
        assert pc.allowed(argv, stdin), argv
        self.calls.append(argv)
        for key, res in self.over.items():
            if key(argv):
                return res(argv) if callable(res) else res
        return self.default(argv, stdin)


def _levels(host, **kw):
    kw.setdefault("which", lambda t: "/usr/bin/" + t)
    kw.setdefault("host_checks", lambda p: True)
    rep = pc.collect(run=host, **kw)
    return rep, {(l.split()[0], l.split()[1]) for l in rep.lines}


def _fail(rc=1, out=""):
    return lambda argv: subprocess.CompletedProcess(argv, rc, out, "")


def test_a_healthy_fake_host_has_no_failures():
    rep, _ = _levels(FakeHost())
    assert rep.counts["FAIL"] == 0, rep.lines


def test_an_unidentified_host_stops_everything_else():
    host = FakeHost()
    host.over[lambda a: a[0] == "ip"] = subprocess.CompletedProcess([], 0, "inet 10.0.0.9/24\n", "")
    rep, lv = _levels(host)
    assert ("[FAIL]", "C10") in lv
    assert not any(a[0] in ("docker", "nsenter") for a in host.calls)


def test_identity_needs_the_compose_file_and_the_socket_too():
    rep, lv = _levels(FakeHost(), host_checks=lambda p: False)
    assert ("[FAIL]", "C10") in lv


@pytest.mark.parametrize("name,match", [
    ("docker ps fails", lambda a: len(a) > 3 and a[3] == "ps"),
    ("compose fails", lambda a: len(a) > 3 and a[3] == "compose"),
    ("ports unreadable", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "Ports" in a[5]),
    ("restart policy unreadable", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "RestartPolicy" in a[5]),
    ("pid unreadable", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "Pid" in a[5]),
    ("crontab unreadable", lambda a: a[0] == "crontab"),
    ("timers unreadable", lambda a: a[0] == "systemctl"),
    ("logs unreadable", lambda a: len(a) > 3 and a[3] == "logs"),
    ("who unreadable", lambda a: a[0] == "who"),
    ("probe fails", lambda a: len(a) > 4 and a[3] == "exec" and "-i" in a),
    ("nsenter fails", lambda a: a[0] == "nsenter"),
])
def test_a_failed_read_is_a_FAIL_never_a_pass(name, match):
    host = FakeHost()
    host.over[match] = _fail()
    rep, _ = _levels(host)
    assert rep.counts["FAIL"] >= 1, (name, rep.lines)


@pytest.mark.parametrize("name,match,value", [
    ("empty container list", lambda a: len(a) > 3 and a[3] == "ps", ""),
    ("empty services", lambda a: len(a) > 3 and a[3] == "compose", ""),
    ("ports not json", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "Ports" in a[5], "SENTINEL_STATUS"),
    ("ports published", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "Ports" in a[5], '{"8000/tcp":[{"HostPort":"8000"}]}'),
    ("restart policy wrong shape", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "RestartPolicy" in a[5], '{"Name":"zzqx"}'),
    ("pid not a number", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "Pid" in a[5], "abc"),
    ("network members empty", lambda a: len(a) > 3 and a[3] == "network", ""),
    ("network members lack the backend", lambda a: len(a) > 3 and a[3] == "network", "olbostrade-db ibkr-gateway "),
    ("a malformed established line hides beside a good one", lambda a: a[0] == "nsenter" and a[-1] != pc.SS_LISTEN[-1],
     '0 0 172.18.0.2:41732 [::ffff:8.17.22.31]:4001 users:(("java",pid=77,fd=88))\ngarbage\n'),
    ("empty networks", lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "Networks" in a[5], ""),
    ("no java listener", lambda a: a[0] == "nsenter" and a[-1] == pc.SS_LISTEN[-1], 'LISTEN 0 5 0.0.0.0:4002 0.0.0.0:* users:(("socat",pid=1,fd=1))\n'),
    ("no established session", lambda a: a[0] == "nsenter" and a[-1] != pc.SS_LISTEN[-1], ""),
    ("timers show a gateway timer", lambda a: a[0] == "systemctl", "n/a n/a n/a n/a ibkr-gateway.timer x\n"),
])
def test_empty_or_malformed_reads_are_failures(name, match, value):
    host = FakeHost()
    host.over[match] = subprocess.CompletedProcess([], 0, value, "")
    rep, _ = _levels(host)
    assert rep.counts["FAIL"] >= 1, (name, rep.lines)


@pytest.mark.parametrize("mutate", [
    lambda d: d.__setitem__("health", {"status": 500, "summary": None}),
    lambda d: d.__setitem__("pending", {"status": 401, "summary": None}),
    lambda d: d["open_orders"]["summary"].__setitem__("reliable", False),
    lambda d: d["open_orders"]["summary"].__setitem__("source_refreshed", False),
    lambda d: d["open_orders"]["summary"].__setitem__("top_level_complete", False),
    lambda d: d["open_orders"]["summary"].__setitem__("missing_required", {"remaining": 1}),
    lambda d: d["open_orders"]["summary"].__setitem__("stop_without_trigger", 1),
    lambda d: d["open_orders"]["summary"].__setitem__("statuses", {"Cancelled": 1}),
    lambda d: d["open_orders"]["summary"].__setitem__("statuses_unknown", 1),
    lambda d: d["open_orders"]["summary"].__setitem__("types", {"MKT": 1}),
    lambda d: d["open_orders"]["summary"].__setitem__("types_unknown", 1),
    lambda d: d["open_orders"]["summary"].__setitem__("without_stop_count", None),
])
def test_route_problems_fail_the_report(mutate):
    d = json.loads(_valid_probe_json())
    mutate(d)
    rep, _ = _levels(FakeHost(probe=json.dumps(d)))
    assert rep.counts["FAIL"] >= 1, rep.lines


def _summary(**kw):
    d = json.loads(_valid_probe_json())
    return d


HOSTILE = [
    ("kill engaged is a string", lambda d: d["kill_switch"]["summary"].__setitem__("engaged", "SENTINEL")),
    ("kill engaged is null", lambda d: d["kill_switch"]["summary"].__setitem__("engaged", None)),
    ("health status truthy not bool", lambda d: d["health"]["summary"].__setitem__("status_ok", 1)),
    ("broker_connected null", lambda d: d["health"]["summary"].__setitem__("broker_connected", None)),
    ("pending count bool", lambda d: d["pending"]["summary"].__setitem__("count", True)),
    ("pending count negative", lambda d: d["pending"]["summary"].__setitem__("count", -1)),
    ("pending count huge", lambda d: d["pending"]["summary"].__setitem__("count", 10**12)),
    ("unknown statuses key", lambda d: d["open_orders"]["summary"]["statuses"].__setitem__("SENTINEL_STATUS", 1)),
    ("unknown types key", lambda d: d["open_orders"]["summary"]["types"].__setitem__("ZZQX", 1)),
    ("unknown missing_required key", lambda d: d["open_orders"]["summary"]["missing_required"].__setitem__("DU1234567", 1)),
    ("histogram value not int", lambda d: d["open_orders"]["summary"]["statuses"].__setitem__("PreSubmitted", "SENTINEL")),
    ("histogram value zero", lambda d: d["open_orders"]["summary"]["statuses"].__setitem__("PreSubmitted", 0)),
    ("bool flag is a string", lambda d: d["open_orders"]["summary"].__setitem__("reliable", "SENTINEL")),
    ("bool flag is truthy int", lambda d: d["open_orders"]["summary"].__setitem__("available", 1)),
    ("count is null", lambda d: d["open_orders"]["summary"].__setitem__("protective_order_count", None)),
    ("count is bool", lambda d: d["open_orders"]["summary"].__setitem__("order_count", True)),
    ("extra key in orders summary", lambda d: d["open_orders"]["summary"].__setitem__("account", "DU1234567")),
    ("missing key in orders summary", lambda d: d["open_orders"]["summary"].pop("bad_quantities")),
    ("mode outside vocabulary", lambda d: d["execution_mode"]["summary"].__setitem__("mode", "SENTINEL")),
]


@pytest.mark.parametrize("name,mutate", HOSTILE, ids=[h[0] for h in HOSTILE])
def test_hostile_summaries_are_rejected_before_they_can_be_printed(name, mutate):
    d = json.loads(_valid_probe_json())
    mutate(d)
    assert pc.validate_probe(json.dumps(d)) is None
    rep, _ = _levels(FakeHost(probe=json.dumps(d)))
    assert rep.counts["FAIL"] >= 1
    assert not any(s in "\n".join(rep.lines) for s in SENTINELS)


@pytest.mark.parametrize("name,mutate", [
    ("health status not ok", lambda d: d["health"]["summary"].__setitem__("status_ok", False)),
    ("broker disconnected", lambda d: d["health"]["summary"].__setitem__("broker_connected", False)),
    ("mode unknown", lambda d: d["execution_mode"]["summary"].__setitem__("mode", "unknown")),
    ("positions open but no orders and no unprotected list", lambda d: d["open_orders"]["summary"].update(
        order_count=0, declared_order_count=0, protective_order_count=0, open_position_count=2, statuses={}, types={})),
    ("positions without stop", lambda d: d["open_orders"]["summary"].__setitem__("without_stop_count", 1)),
    ("malformed rows dropped by the probe", lambda d: d["open_orders"]["summary"].__setitem__("malformed_rows", 1)),
    ("orders was not a list", lambda d: d["open_orders"]["summary"].__setitem__("orders_is_list", False)),
    ("declared count disagrees", lambda d: d["open_orders"]["summary"].__setitem__("declared_order_count", 5)),
    ("histograms do not add up", lambda d: d["open_orders"]["summary"].__setitem__("statuses", {"PreSubmitted": 3})),
    ("protective exceeds total", lambda d: d["open_orders"]["summary"].__setitem__("protective_order_count", 9)),
    ("bad quantities", lambda d: d["open_orders"]["summary"].__setitem__("bad_quantities", 1)),
], ids=lambda x: x if isinstance(x, str) else "")
def test_a_200_with_a_bad_state_is_never_a_clean_result(name, mutate):
    d = json.loads(_valid_probe_json())
    mutate(d)
    assert pc.validate_probe(json.dumps(d)) is not None           # well-formed, so the CHECKS must catch it
    rep, _ = _levels(FakeHost(probe=json.dumps(d)))
    assert rep.counts["FAIL"] >= 1, rep.lines


def test_the_probe_reports_malformed_rows_non_list_orders_and_bad_quantities():
    rows = [_order(), "SENTINEL_STATUS", None, _order(remaining=0), _order(quantity=-1)]
    s = pc.validate_probe(_run_probe(_good_responses(rows)))["open_orders"]["summary"]
    assert s["malformed_rows"] == 2 and s["bad_quantities"] == 2 and s["order_count"] == 3 and s["declared_order_count"] == 5
    bad = _good_responses(**{"/api/portfolio/open-orders": (200, json.dumps({
        "available": True, "source": "refreshed", "unprotected_is_reliable": True, "order_count": 0, "protective_order_count": 0,
        "open_position_count": 1, "positions_without_stop": [], "orders": "SENTINEL_STATUS"}).encode())})
    s = pc.validate_probe(_run_probe(bad))["open_orders"]["summary"]
    assert s["orders_is_list"] is False and s["order_count"] == 0


def test_warnings_are_never_a_clean_exit(monkeypatch, capsys):
    host = FakeHost()
    host.over[lambda a: a[0] == "crontab"] = subprocess.CompletedProcess([], 0, "0 3 * * * /x/backup_db.sh\n", "")
    rep, lv = _levels(host)
    assert rep.counts["WARN"] >= 1 and rep.counts["FAIL"] == 0
    monkeypatch.setattr(pc, "collect", lambda: rep)
    monkeypatch.setattr(pc.os, "geteuid", lambda: 0)
    monkeypatch.setattr(pc.os.path, "exists", lambda p: False)
    assert pc.main() == 3
    out = capsys.readouterr().out
    assert "DIAGNOSTIC ONLY" in out and "passes no preflight gate" in out


def test_a_broker_address_not_in_the_verified_list_fails(tmp_path, monkeypatch):
    (tmp_path / "expected-broker-ips.txt").write_text("8.17.22.31\n")
    monkeypatch.setattr(pc, "WORK", str(tmp_path))
    rep, _ = _levels(FakeHost())
    assert not any(l.startswith("[FAIL] C07") for l in rep.lines), rep.lines
    (tmp_path / "expected-broker-ips.txt").write_text("1.2.3.4\nnot-an-ip\n")
    rep, _ = _levels(FakeHost())
    assert any(l.startswith("[FAIL] C07") for l in rep.lines)


# ── 6. redaction: sentinels in every untrusted input never reach the report ─

def test_the_report_contains_no_sentinel_even_when_every_input_is_hostile():
    d = json.loads(_valid_probe_json())
    host = FakeHost(probe=json.dumps(d))
    host.over[lambda a: len(a) > 3 and a[3] == "ps"] = subprocess.CompletedProcess(
        [], 0, "olbostrade-backend running\nolbostrade-db running\nibkr-gateway running\nolbostrade-frontend-1 running\ncaddy-1 running\n"
               "secret-container-name SENTINEL_STATUS\n", "")
    host.over[lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "Networks" in a[5]] = subprocess.CompletedProcess([], 0, "secret-net-name ", "")
    host.over[lambda a: len(a) > 3 and a[3] == "network"] = subprocess.CompletedProcess([], 0, "olbostrade-backend secret-container-name ", "")
    host.over[lambda a: len(a) > 4 and a[3:5] == ["inspect", "-f"] and "RestartPolicy" in a[5]] = subprocess.CompletedProcess(
        [], 0, '{"Name":"SENTINEL_STATUS","MaximumRetryCount":0}', "")
    host.over[lambda a: len(a) > 3 and a[3] == "logs"] = subprocess.CompletedProcess([], 0, "sk-test-do-not-print DU1234567 Login has completed\n", "")
    host.over[lambda a: a[0] == "crontab"] = subprocess.CompletedProcess([], 0, "* * * * * /opt/ZZQX/DU1234567.sh --key=sk-test-do-not-print\n", "")
    host.over[lambda a: a[0] == "who"] = subprocess.CompletedProcess([], 0, "ZZQX pts/0 424242\n", "")
    host.over[lambda a: a[0] == "nsenter" and a[-1] != pc.SS_LISTEN[-1]] = subprocess.CompletedProcess(
        [], 0, '0 0 a SENTINEL_STATUS:4001 users:(("DU1234567",pid=1,fd=1))\n', "")
    rep, _ = _levels(host)
    text = "\n".join(rep.lines)
    for s in SENTINELS:
        assert s not in text, s


def test_a_normal_report_contains_no_container_or_network_names():
    rep, _ = _levels(FakeHost())
    text = "\n".join(rep.lines)
    for name in ("olbostrade-frontend-1", "caddy-1", "net1", "docker_default"):      # discovered names; the three fixed ones are constants
        assert name not in text, name


# ── 7. refusals ─────────────────────────────────────────────────────────────

def test_it_refuses_on_a_marked_host_and_when_not_root(monkeypatch, capsys):
    monkeypatch.setattr(pc.os.path, "exists", lambda p: p == pc.MARKER)
    monkeypatch.setattr(pc, "collect", lambda: pytest.fail("ran"))
    assert pc.main() == 2
    monkeypatch.setattr(pc.os.path, "exists", lambda p: False)
    monkeypatch.setattr(pc.os, "geteuid", lambda: 1000)
    assert pc.main() == 2


def test_an_unidentified_host_exits_2(monkeypatch, capsys):
    rep = pc.Report()
    rep.fail("C10", "this host is not positively identified as Hetzner")
    monkeypatch.setattr(pc, "collect", lambda: rep)
    monkeypatch.setattr(pc.os, "geteuid", lambda: 0)
    monkeypatch.setattr(pc.os.path, "exists", lambda p: False)
    assert pc.main() == 2


def test_the_marker_and_identity_constants_are_fixed():
    assert pc.MARKER == "/etc/olbos/gateway-manual-start"
    assert pc.HETZNER_IP == "46.224.0.213"
    assert pc.DOCKER == ["docker", "--host", "unix:///var/run/docker.sock"]


def test_the_keyed_reads_carry_the_operator_session_and_a_failing_one_still_fails(tmp_path, monkeypatch):
    """A signed-in run sends the cookie on all four keyed routes (never on /health); no route's failure is hidden by another."""
    import urllib.error
    token = tmp_path / "session"
    token.write_text("synthetic-token\n")
    monkeypatch.setattr(pc, "BACKEND_PROBE", pc.BACKEND_PROBE.replace("/tmp/cutover-session", str(token)))
    seen = {}

    class Watch(dict):
        def __getitem__(self, path):
            return super().__getitem__(path)
    real = urllib.request.Request

    def spy(url, **kw):
        seen[url.removeprefix("http://127.0.0.1:8000")] = kw.get("headers", {})
        return real(url, **kw)
    monkeypatch.setattr(urllib.request, "Request", spy)
    failing = _good_responses(**{"/api/trade-desk/kill-switch": urllib.error.HTTPError("u", 500, "x", {}, None)})
    out = _run_probe(failing)
    data = pc.validate_probe(out)
    assert data["kill_switch"] == {"status": 500, "summary": None} and data["open_orders"]["status"] == 200
    assert "synthetic-token" not in out
    keyed = [p for p in seen if p != "/health"]
    assert len(keyed) == 4 and all(seen[p].get("Cookie") == "olbos_session=synthetic-token" for p in keyed)
    assert "Cookie" not in seen["/health"]
    token.unlink()
    seen.clear()
    _run_probe(_good_responses())
    assert all("Cookie" not in h for h in seen.values())
