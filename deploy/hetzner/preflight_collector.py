#!/usr/bin/env python3
"""Read-only preflight collector for the Hetzner side of the cutover sheet (blocking items 3 and 7).

Run ONCE on Hetzner, as root, outside any cutover window:  python3 deploy/hetzner/preflight_collector.py

This is a DIAGNOSTIC. A clean report is evidence that the real stack has the shapes the sheet's scripts assume. It is
NOT proof that the cutover is safe and it does not pass any preflight gate: items 1, 2, 4, 5 and 6 still need the owner.

WHAT IT NEVER DOES.
  * It changes nothing. Every command is matched against EXACT argv templates (`allowed`): no flag, path, container or
    stdin outside the templates is accepted, `docker` is pinned to the local socket, and the environment passed to
    subprocesses is a fixed minimum (no DOCKER_HOST, no proxy variables).
  * The only code it runs in the backend container is BACKEND_PROBE (compared byte for byte, as stdin, before it runs).
    It sends HTTP GETs to fixed paths on 127.0.0.1:8000 through an opener with NO proxy and NO redirects, reads a bounded
    body, and prints ONLY a validated summary (ints, booleans and a fixed vocabulary). The raw payload never leaves the
    container.
  * It prints no secret, key, identifier, symbol, container or network name, or any value it did not validate against a
    fixed vocabulary or type. Unknown values are counted, never echoed. Exceptions are never printed.
  * It fails closed: a command that errors, times out or returns nothing where something is required is a FAIL.

It refuses to run unless the host is positively identified as Hetzner (its public address is present, the Hetzner
compose file exists, the local Docker socket exists) and the Contabo manual-start marker is absent. A missing marker is
not treated as proof of identity.

Exit status: 0 only if there are no FAIL and no WARN; 1 if any FAIL; 3 if there are warnings but no failure; 2 if refused.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import sys
from collections import Counter

MARKER = "/etc/olbos/gateway-manual-start"          # fixed: no override
HETZNER_IP = "46.224.0.213"
APP_DIR = "/opt/olbostrade"
DOCKER_SOCKET = "/var/run/docker.sock"
WORK = os.environ.get("CUTOVER_WORK", "/root/cutover")     # only ever READ (expected-broker-ips.txt)
BACKEND, DB, GATEWAY = "olbostrade-backend", "olbostrade-db", "ibkr-gateway"
SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
DOCKER = ["docker", "--host", "unix://" + DOCKER_SOCKET]

STATES = {"running", "exited", "created", "paused", "restarting", "removing", "dead"}
POLICIES = {"no", "always", "unless-stopped", "on-failure"}
KNOWN_SCRIPTS = {"ibkr_watchdog.sh", "backup_db.sh", "mem_sampler.sh", "ibkr_mem_sampler.sh"}
OWNERS = {"java": "java", "socat": "socat"}
BROKER_PORTS = (4000, 4001)
RESTING = {"PreSubmitted", "Submitted"}
REQUIRED_FIELDS = ("symbol", "action", "order_type", "quantity", "remaining", "status")
ROUTES = ("health", "open_orders", "execution_mode", "kill_switch", "pending")

LISTENER_CHECK = "grep -qi ':0FA2 .* 0A ' /proc/net/tcp /proc/net/tcp6"
INSPECT_FORMATS = {
    "{{json .NetworkSettings.Ports}}": {BACKEND},
    "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}": {BACKEND},
    "{{json .HostConfig.RestartPolicy}}": {GATEWAY},
    "{{.State.Pid}}": {GATEWAY},
}
NET_FORMAT = "{{range .Containers}}{{.Name}} {{end}}"
PS_FORMAT = "{{.Names}} {{.State}}"
SS_LISTEN = ["ss", "-Htlnp", "sport = :4002"]
SS_ESTABLISHED = ["ss", "-Htnp", "state", "established", "( dport = :4000 or dport = :4001 )"]
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# The only code ever executed inside the backend container. GET only, fixed paths, no proxy, no redirects, a bounded read,
# and a summary built from a fixed vocabulary: nothing from a payload is printed except validated ints and booleans.
BACKEND_PROBE = r'''
import json, os, urllib.error, urllib.request
BASE = "http://127.0.0.1:8000"
LIMIT = 2000000
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
KEY = os.environ.get("SECRET_KEY", "")
SESSION = "/tmp/cutover-session"          # the operator's own sign-in (operator sheet a0-login.sh), only read here
SAFE_STATUS = {"PreSubmitted", "Submitted", "Cancelled", "Filled", "Inactive", "PendingSubmit", "PendingCancel", "ApiPending", "ApiCancelled"}
SAFE_TYPES = {"STP", "STP LMT", "LMT", "MKT", "TRAIL", "TRAIL LIMIT", "MOC", "LOC"}
REQUIRED = ("symbol", "action", "order_type", "quantity", "remaining", "status")
TOP = ("available", "source", "unprotected_is_reliable", "order_count", "protective_order_count", "open_position_count",
       "positions_without_stop", "orders")
def session():
    try:
        with open(SESSION) as f:
            token = f.read(4096).strip()
    except OSError:
        return {}
    return {"Cookie": "olbos_session=" + token} if token.isascii() and token.isprintable() and token else {}
def get(path, keyed):
    req = urllib.request.Request(BASE + path, method="GET", headers={"X-Api-Key": KEY, **session()} if keyed else {})
    try:
        with OPENER.open(req, timeout=15) as r:
            if not r.geturl().startswith(BASE + "/"):
                return -3, None
            raw = r.read(LIMIT + 1)
            if len(raw) > LIMIT:
                return -2, None
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return -1, None
def num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**9 else None
def hist(values, safe):
    known, unknown = {}, 0
    for v in values:
        if isinstance(v, str) and v in safe:
            known[v] = known.get(v, 0) + 1
        else:
            unknown += 1
    return known, unknown
def s_health(b):
    return {"status_ok": isinstance(b, dict) and b.get("status") == "ok",
            "broker_connected": b.get("broker_connected") if isinstance(b, dict) and isinstance(b.get("broker_connected"), bool) else None}
def qty_ok(o):
    q, r = o.get("quantity"), o.get("remaining")
    num_ = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    return num_(q) and num_(r) and q > 0 and 0 < r <= q
def s_orders(b):
    if not isinstance(b, dict):
        return None
    raw = b.get("orders")
    is_list = isinstance(raw, list)
    rows = raw if is_list else []
    orders = [o for o in rows if isinstance(o, dict)]
    missing = {f: sum(1 for o in orders if o.get(f) in (None, "")) for f in REQUIRED}
    stops = sum(1 for o in orders if o.get("order_type") in ("STP", "STP LMT") and not o.get("stop_price"))
    st, st_unknown = hist([o.get("status") for o in orders], SAFE_STATUS)
    ty, ty_unknown = hist([o.get("order_type") for o in orders], SAFE_TYPES)
    pos = b.get("positions_without_stop")
    return {"top_level_complete": all(k in b for k in TOP), "orders_is_list": is_list, "available": b.get("available") is True,
            "source_refreshed": b.get("source") == "refreshed", "reliable": b.get("unprotected_is_reliable") is True,
            "order_count": min(len(orders), 10**6), "malformed_rows": min(len(rows) - len(orders), 10**6),
            "declared_order_count": num(b.get("order_count")), "protective_order_count": num(b.get("protective_order_count")),
            "open_position_count": num(b.get("open_position_count")),
            "without_stop_count": len(pos) if isinstance(pos, list) else None,
            "bad_quantities": sum(1 for o in orders if not qty_ok(o)),
            "missing_required": {k: v for k, v in missing.items() if v}, "stop_without_trigger": stops,
            "statuses": st, "statuses_unknown": st_unknown, "types": ty, "types_unknown": ty_unknown}
def s_mode(b):
    m = b.get("mode") if isinstance(b, dict) else None
    return {"mode": m if m in ("manual", "copilot", "autopilot") else "unknown"}
def s_kill(b):
    e = b.get("engaged") if isinstance(b, dict) else None
    return {"engaged": e if isinstance(e, bool) else None}
def s_pending(b):
    return {"count": num(b.get("count")) if isinstance(b, dict) else None}
SUMMARISE = {"health": s_health, "open_orders": s_orders, "execution_mode": s_mode, "kill_switch": s_kill, "pending": s_pending}
out = {}
for name, path, keyed in (("health", "/health", False), ("open_orders", "/api/portfolio/open-orders", True),
                          ("execution_mode", "/api/trade-desk/execution-mode", True),
                          ("kill_switch", "/api/trade-desk/kill-switch", True), ("pending", "/api/trade-desk/pending", True)):
    status, body = get(path, keyed)
    out[name] = {"status": status, "summary": SUMMARISE[name](body) if status == 200 else None}
print(json.dumps(out))
'''


# ---------------------------------------------------------------- exact argv templates
def allowed(argv: list, stdin: str | None = None) -> bool:
    """True only for the exact read-only commands this collector issues. No flag, path, name or stdin outside a template."""
    if not argv or not all(isinstance(a, str) for a in argv):
        return False
    cmd = argv[0]
    if cmd == "docker":
        if argv[:3] != DOCKER or len(argv) < 4:
            return False
        rest = argv[3:]
        if rest == ["exec", "-i", BACKEND, "python3", "-"]:
            return stdin == BACKEND_PROBE                              # the single immutable probe
        if stdin is not None:
            return False
        if rest == ["ps", "-a", "--format", PS_FORMAT]:
            return True
        if len(rest) == 4 and rest[0] == "inspect" and rest[1] == "-f":
            return rest[3] in INSPECT_FORMATS.get(rest[2], set())
        if len(rest) == 5 and rest[:3] == ["network", "inspect", "-f"] and rest[3] == NET_FORMAT:
            return bool(_NAME.match(rest[4]))
        if rest == ["logs", "--since", "24h", GATEWAY]:
            return True
        if rest == ["compose", "-f", f"{APP_DIR}/docker-compose.hetzner.yml", "--env-file", f"{APP_DIR}/backend/.env.prod",
                    "config", "--services"]:
            return True
        return rest == ["exec", GATEWAY, "sh", "-c", LISTENER_CHECK]
    if stdin is not None:
        return False
    if cmd == "nsenter":
        return (len(argv) >= 6 and argv[1] == "-t" and re.fullmatch(r"[1-9][0-9]{1,6}", argv[2]) is not None
                and argv[3] == "-n" and argv[4:] in (SS_LISTEN, SS_ESTABLISHED))
    return argv in (["crontab", "-l"], ["systemctl", "list-timers", "--all", "--no-legend"], ["who"], ["ip", "-4", "-o", "addr", "show"])


def _run(argv: list, stdin: str | None = None) -> subprocess.CompletedProcess:
    if not allowed(argv, stdin):
        raise PermissionError("the collector refused a command outside its exact read-only templates")
    try:
        return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=60, env=SAFE_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(argv, 124, "", "")        # never echo the exception


# ---------------------------------------------------------------- parsing (the same rules as the sheet's d2 script)
def normalise_peer(peer: str) -> str:
    """`[::ffff:8.17.22.31]:4001` or `8.17.22.31:4001` -> `8.17.22.31`."""
    ip = peer.rsplit(":", 1)[0]
    ip = ip[1:] if ip.startswith("[") else ip
    ip = ip[:-1] if ip.endswith("]") else ip
    return ip[len("::ffff:"):] if ip.startswith("::ffff:") else ip


def _owner(field: str | None) -> str:
    m = re.search(r'users:\(\("([^"]+)"', field or "")
    return OWNERS.get(m.group(1), "other") if m else "none"


def parse_established(text: str) -> tuple[list[dict], int]:
    """Returns (validated rows, number of non-empty lines that could not be parsed). Dropped lines are counted, never hidden."""
    rows, dropped = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 4)
        if len(parts) < 4:
            dropped += 1
            continue
        ip, port = normalise_peer(parts[3]), parts[3].rsplit(":", 1)[-1]
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            dropped += 1                                           # an unparsable peer is counted, never echoed
            continue
        rows.append({"ip": ip, "port": int(port) if port.isdigit() else None, "owner": _owner(parts[4] if len(parts) > 4 else None)})
    return rows, dropped


def parse_listener(text: str) -> list[str]:
    return [_owner(line) for line in text.splitlines() if line.strip()]


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _count(v) -> bool:
    return _int(v) and 0 <= v < 10**9


def _bool(v) -> bool:
    return isinstance(v, bool)


def _hist(h, vocab) -> bool:
    return isinstance(h, dict) and all(k in vocab and _count(v) and v > 0 for k, v in h.items())


STATUS_VOCAB = {"PreSubmitted", "Submitted", "Cancelled", "Filled", "Inactive", "PendingSubmit", "PendingCancel", "ApiPending", "ApiCancelled"}
TYPE_VOCAB = {"STP", "STP LMT", "LMT", "MKT", "TRAIL", "TRAIL LIMIT", "MOC", "LOC"}
MODES = {"manual", "copilot", "autopilot", "unknown"}
ORDER_KEYS = {"top_level_complete", "orders_is_list", "available", "source_refreshed", "reliable", "order_count", "malformed_rows",
              "declared_order_count", "protective_order_count", "open_position_count", "without_stop_count", "bad_quantities",
              "missing_required", "stop_without_trigger", "statuses", "statuses_unknown", "types", "types_unknown"}
ORDER_BOOLS = ("top_level_complete", "orders_is_list", "available", "source_refreshed", "reliable")
ORDER_COUNTS = ("order_count", "malformed_rows", "declared_order_count", "protective_order_count", "open_position_count",
                "without_stop_count", "bad_quantities", "stop_without_trigger", "statuses_unknown", "types_unknown")


def _valid_summary(name: str, s) -> bool:
    """Exact keys, exact types, fixed vocabularies. Anything else is rejected, so nothing unvalidated can be printed."""
    if not isinstance(s, dict):
        return False
    if name == "health":
        return set(s) == {"status_ok", "broker_connected"} and _bool(s["status_ok"]) and _bool(s["broker_connected"])
    if name == "execution_mode":
        return set(s) == {"mode"} and s["mode"] in MODES
    if name == "kill_switch":
        return set(s) == {"engaged"} and _bool(s["engaged"])
    if name == "pending":
        return set(s) == {"count"} and _count(s["count"])
    if set(s) != ORDER_KEYS:
        return False
    return (all(_bool(s[k]) for k in ORDER_BOOLS) and all(_count(s[k]) for k in ORDER_COUNTS)
            and _hist(s["statuses"], STATUS_VOCAB) and _hist(s["types"], TYPE_VOCAB)
            and _hist(s["missing_required"], set(REQUIRED_FIELDS)))


def validate_probe(stdout: str) -> dict | None:
    """The host never trusts the probe's output: exact keys, exact types and vocabularies, or the whole result is rejected."""
    try:
        data = json.loads(stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not isinstance(data, dict) or set(data) != set(ROUTES):
        return None
    for name, entry in data.items():
        if not isinstance(entry, dict) or set(entry) != {"status", "summary"} or not _int(entry["status"]):
            return None
        if entry["status"] == 200:
            if not _valid_summary(name, entry["summary"]):
                return None
        elif entry["summary"] is not None:
            return None
    return data


# ---------------------------------------------------------------- the report
class Report:
    def __init__(self):
        self.lines, self.counts = [], Counter()

    def add(self, level: str, cid: str, message: str):
        self.counts[level] += 1
        self.lines.append(f"[{level}] {cid} {message}")

    def passed(self, cid, msg): self.add("PASS", cid, msg)
    def warn(self, cid, msg): self.add("WARN", cid, msg)
    def fail(self, cid, msg): self.add("FAIL", cid, msg)
    def info(self, cid, msg): self.add("INFO", cid, msg)


def _ok(result) -> bool:
    return result is not None and result.returncode == 0


def collect(run=_run, which=None, host_checks=None) -> Report:
    import shutil
    which = which or shutil.which
    r = Report()
    for tool in ("docker", "nsenter", "ss", "python3", "sha256sum", "scp"):
        (r.passed if which(tool) else r.fail)("C00", f"tool {tool} {'present' if which(tool) else 'MISSING'}")

    # C10 positive host identity, before anything else touches the stack
    exists = host_checks or (lambda p: os.path.exists(p))
    ip = run(["ip", "-4", "-o", "addr", "show"])
    has_ip = _ok(ip) and re.search(rf"(?<![0-9.]){re.escape(HETZNER_IP)}(?![0-9.])", ip.stdout) is not None
    identity = has_ip and exists(f"{APP_DIR}/docker-compose.hetzner.yml") and exists(DOCKER_SOCKET)
    if not identity:
        r.fail("C10", "this host is not positively identified as Hetzner (public address, compose file and local Docker "
                      "socket must all be present); nothing else was checked")
        return r
    r.passed("C10", "host identified as Hetzner (public address, compose file and Docker socket present)")

    # C01 containers: states for the expected three, counts for the rest
    ps = run(DOCKER + ["ps", "-a", "--format", PS_FORMAT])
    rows = [ln.split(None, 1) for ln in ps.stdout.splitlines() if ln.strip()] if _ok(ps) else []
    if not rows or any(len(x) != 2 for x in rows):
        r.fail("C01", "docker did not answer with a usable container list; every later container check is unreliable")
        return r
    states = {n: (s if s in STATES else "unknown") for n, s in rows}
    for name in (BACKEND, DB, GATEWAY):
        (r.passed if states.get(name) == "running" else r.fail)("C01", f"container {name} state={states.get(name, 'ABSENT')}")
    others = [n for n in states if n not in (BACKEND, DB, GATEWAY)]
    r.info("C01", f"{len(others)} other container(s); states: {dict(Counter(states[n] for n in others))}")
    for kind in ("frontend", "caddy"):
        (r.passed if any(kind in n for n in states) else r.fail)("C01", f"a container whose name contains '{kind}' exists (a4-stop-backend.sh matches on it)")

    # C02 compose services used by the sheet
    comp = run(DOCKER + ["compose", "-f", f"{APP_DIR}/docker-compose.hetzner.yml", "--env-file", f"{APP_DIR}/backend/.env.prod",
                         "config", "--services"])
    services = set(comp.stdout.split()) if _ok(comp) else None
    if services is None or not services:
        r.fail("C02", "docker compose could not list the services")
    else:
        missing = sorted({"backend", "frontend", "caddy"} - services)
        (r.passed if not missing else r.fail)("C02", f"the sheet's services backend/frontend/caddy present: {not missing}; {len(services)} service(s) in total")

    # C03 ports and networks
    ports = run(DOCKER + ["inspect", "-f", "{{json .NetworkSettings.Ports}}", BACKEND])
    try:
        parsed = json.loads(ports.stdout) if _ok(ports) else None
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        r.fail("C03", "could not read the backend's published ports")
    else:
        bound = sum(1 for v in parsed.values() if v)
        (r.passed if bound == 0 else r.fail)("C03", f"backend published ports: {bound}")
    nets_out = run(DOCKER + ["inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}", BACKEND])
    nets = nets_out.stdout.split() if _ok(nets_out) else []
    if not nets or not all(_NAME.match(n) for n in nets):
        r.fail("C03", "could not read the backend's networks (empty or invalid)")
    for i, n in enumerate(nets, 1):
        if not _NAME.match(n):
            continue
        mem = run(DOCKER + ["network", "inspect", "-f", NET_FORMAT, n])
        if not _ok(mem):
            r.fail("C03", f"network #{i}: could not read its members")
            continue
        members = mem.stdout.split()
        if not members or BACKEND not in members:
            r.fail("C03", f"network #{i}: member list is empty or does not contain the inspected backend")
            continue
        strangers = [m for m in members if m not in (BACKEND, DB, GATEWAY)]
        (r.passed if not strangers else r.warn)("C03", f"network #{i}: {len(members)} member(s), {len(strangers)} outside the sheet's allowed set")

    # C04 restart policy: validated fields only
    pol = run(DOCKER + ["inspect", "-f", "{{json .HostConfig.RestartPolicy}}", GATEWAY])
    try:
        p = json.loads(pol.stdout) if _ok(pol) else None
    except ValueError:
        p = None
    if isinstance(p, dict) and set(p) == {"Name", "MaximumRetryCount"} and p["Name"] in POLICIES | {""} and _int(p["MaximumRetryCount"]):
        r.passed("C04", f"gateway restart policy: name={p['Name'] or 'none'} retries={p['MaximumRetryCount']} (the shape d4 compares)")
    else:
        r.fail("C04", "the gateway's restart-policy value is missing or not the {Name, MaximumRetryCount} shape")

    # C05 crontab and timers: counts and known script names only
    cron = run(["crontab", "-l"])
    if not _ok(cron):
        r.fail("C05", "could not read the crontab")
    else:
        scripts = {os.path.basename(t) for line in cron.stdout.splitlines() if line.strip() and not line.startswith("#")
                   for t in line.split() if t.endswith(".sh")}
        known = sorted(scripts & KNOWN_SCRIPTS)
        r.info("C05", f"scheduled scripts: known {known}; other {len(scripts - KNOWN_SCRIPTS)}")
        (r.passed if "ibkr_watchdog.sh" in scripts else r.warn)("C05", "the watchdog line the sheet comments out (#CUTOVER#) is present")
    timers = run(["systemctl", "list-timers", "--all", "--no-legend"])
    if not _ok(timers):
        r.fail("C05", "could not read the systemd timers")
    else:
        gw = sum(1 for line in timers.stdout.splitlines() if re.search("ibkr|gateway", line, re.I))
        (r.passed if gw == 0 else r.fail)("C05", f"gateway-related systemd timers: {gw}")

    # C06 application routes (GET only, summarised inside the container)
    probe = run(DOCKER + ["exec", "-i", BACKEND, "python3", "-"], BACKEND_PROBE)
    data = validate_probe(probe.stdout) if _ok(probe) else None
    if data is None:
        r.fail("C06", "the in-container GET probe produced no valid result (all five routes must answer in the expected shape)")
    else:
        for name in ROUTES:
            st = data[name]["status"]
            (r.passed if st == 200 else r.fail)("C06", f"GET {name}: HTTP {st if 100 <= st <= 599 else 'error'}"
                                                       + ("" if st == 200 else " (a 401 means the sheet's keyed calls need another route to authenticate)"))
        o = data["open_orders"]["summary"]
        if o:
            r.info("C06", "open-orders summary: " + json.dumps(o, sort_keys=True))
            complete = (o["top_level_complete"] and o["available"] and o["source_refreshed"] and o["reliable"]
                        and _int(o["protective_order_count"]) and _int(o["open_position_count"]) and _int(o["without_stop_count"]))
            (r.passed if complete else r.fail)("C06", "the open-orders payload has every top-level field and is freshly read and reliable")
            h, m = data["health"]["summary"], data["execution_mode"]["summary"]
            (r.passed if h and h["status_ok"] else r.fail)("C06", f"health reports status ok: {bool(h and h['status_ok'])}")
            (r.passed if h and h["broker_connected"] else r.fail)("C06", f"health reports the broker connected: {bool(h and h['broker_connected'])}")
            (r.passed if m and m["mode"] != "unknown" else r.fail)("C06", "execution mode is one of the known values")
            consistent = (o["orders_is_list"] and o["malformed_rows"] == 0 and o["declared_order_count"] == o["order_count"]
                          and sum(o["statuses"].values()) + o["statuses_unknown"] == o["order_count"]
                          and sum(o["types"].values()) + o["types_unknown"] == o["order_count"]
                          and o["protective_order_count"] <= o["order_count"] and o["bad_quantities"] == 0)
            (r.passed if consistent else r.fail)(
                "C06", f"open-orders payload is internally consistent (orders is a list, {o['malformed_rows']} malformed row(s), "
                       f"declared vs counted orders agree, histograms add up, {o['bad_quantities']} bad quantity row(s))")
            covered = (o["without_stop_count"] == 0 and (o["open_position_count"] == 0 or o["order_count"] > 0))
            (r.passed if covered else r.fail)(
                "C06", f"positions without a stop: {o['without_stop_count']}; open positions {o['open_position_count']} vs resting orders "
                       f"{o['order_count']} (a diagnostic only; it does not prove stop coverage)")
            bad = {**o["missing_required"]}
            (r.passed if not bad and not o["stop_without_trigger"] else r.fail)(
                "C06", f"orders missing required fields: {bad or 'none'}; stop orders without a trigger: {o['stop_without_trigger']}")
            odd_status = sorted(set(o["statuses"]) - RESTING)
            (r.passed if not odd_status and o["statuses_unknown"] == 0 else r.fail)(
                "C06", f"order statuses outside the sheet's resting set: {odd_status or 'none'}; unrecognised status values: {o['statuses_unknown']}")
            odd_type = sorted(set(o["types"]) - {"STP", "STP LMT", "LMT"})      # a2 pairs each LMT with a stop
            (r.passed if not odd_type and o["types_unknown"] == 0 else r.fail)(
                "C06", f"order types the snapshot script would reject: {odd_type or 'none'}; unrecognised type values: {o['types_unknown']}")
        r.info("C06", f"execution mode reads '{(data['execution_mode']['summary'] or {}).get('mode')}'; kill switch engaged="
                      f"{(data['kill_switch']['summary'] or {}).get('engaged')}")

    # C07 the gateway namespace: the sheet's `ss` parsing against the real lines
    pid_out = run(DOCKER + ["inspect", "-f", "{{.State.Pid}}", GATEWAY])
    pid = pid_out.stdout.strip() if _ok(pid_out) else ""
    if not re.fullmatch(r"[1-9][0-9]{1,6}", pid):
        r.fail("C07", "the gateway's PID is not readable (is the container running?); the namespace checks were skipped")
    else:
        listen = run(["nsenter", "-t", pid, "-n"] + SS_LISTEN)
        if not _ok(listen):
            r.fail("C07", "could not read the gateway namespace's listeners")
        else:
            owners = parse_listener(listen.stdout)
            (r.passed if "java" in owners else r.fail)("C07", f"port 4002 listener owners {owners} (d2 requires 'java')")
        proc = run(DOCKER + ["exec", GATEWAY, "sh", "-c", LISTENER_CHECK])
        (r.passed if _ok(proc) else r.fail)("C07", "the :0FA2 (4002) listener is visible in /proc/net/tcp")
        est = run(["nsenter", "-t", pid, "-n"] + SS_ESTABLISHED)
        if not _ok(est):
            r.fail("C07", "could not read the gateway namespace's established sessions")
        else:
            rows, dropped = parse_established(est.stdout)
            (r.passed if dropped == 0 else r.fail)("C07", f"established-session lines that could not be parsed: {dropped}")
            unowned = sum(1 for x in rows if x["owner"] != "java")
            if unowned:
                r.warn("C07", f"{unowned} established session(s) to port 4000/4001 are not owned by the gateway's Java process (unresolved)")
            r.info("C07", "established broker sessions (validated addresses only): " + json.dumps(rows))
            (r.passed if any(x["owner"] == "java" and x["port"] in BROKER_PORTS for x in rows) else r.fail)(
                "C07", "at least one Java-owned session to port 4000 or 4001 parses")
            listfile = os.path.join(WORK, "expected-broker-ips.txt")
            if os.path.exists(listfile):
                verified, bad = set(), 0
                for line in open(listfile):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        verified.add(str(ipaddress.ip_address(line)))
                    except ValueError:
                        bad += 1
                unmatched = sorted({x["ip"] for x in rows} - verified)
                (r.passed if rows and not unmatched and not bad else r.fail)(
                    "C07", f"live broker addresses not in expected-broker-ips.txt: {unmatched or 'none'}; unparsable lines in the file: {bad}")
            else:
                r.warn("C07", "expected-broker-ips.txt does not exist yet; write it from the owner-verified addresses, then re-run")

    # C08 the gateway log: a count only
    logs = run(DOCKER + ["logs", "--since", "24h", GATEWAY])
    if not _ok(logs):
        r.fail("C08", "could not read the gateway log")
    else:
        count = (logs.stdout + logs.stderr).count("Login has completed")
        (r.passed if count else r.warn)("C08", f"'Login has completed' appears {count} time(s) in the last 24h of gateway logs")

    # C09 host sessions: a count only
    who = run(["who"])
    if not _ok(who):
        r.fail("C09", "could not count the interactive login sessions")
    else:
        r.info("C09", f"interactive login sessions on the host: {len([x for x in who.stdout.splitlines() if x.strip()])} "
                      f"(run `who -a` yourself to identify each)")
    r.info("C09", "this report cannot prove no other caller can reach the API; that stays the owner's attestation")
    return r


def main() -> int:
    if os.path.exists(MARKER):
        print("refused: the Contabo manual-start marker exists; run this on Hetzner only.", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("refused: run as root (it needs nsenter into the gateway namespace).", file=sys.stderr)
        return 2
    report = collect()
    if any(line.startswith("[FAIL] C10") for line in report.lines):
        print("\n".join(report.lines), file=sys.stderr)
        return 2
    print("\n".join(report.lines))
    c = report.counts
    print(f"\nSUMMARY pass={c['PASS']} warn={c['WARN']} fail={c['FAIL']}")
    print("DIAGNOSTIC ONLY: this report passes no preflight gate and does not show that the cutover is safe. "
          "Preflight items 1, 2, 4, 5 and 6 still need the owner. Every WARN is unresolved until read by hand.")
    print("Nothing was changed. The report contains no secret, identifier, symbol, container or network name, or raw payload.")
    return 1 if c["FAIL"] else (3 if c["WARN"] else 0)


if __name__ == "__main__":
    sys.exit(main())
