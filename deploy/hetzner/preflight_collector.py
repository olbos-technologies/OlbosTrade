#!/usr/bin/env python3
"""Read-only preflight collector for the Hetzner side of the cutover sheet (blocking items 3 and 7).

Run ONCE on Hetzner, as root, outside any cutover window:  python3 deploy/hetzner/preflight_collector.py

WHAT IT DOES. It checks that the real stack has the shapes the cutover sheet's scripts assume (container,
network and service names, Docker JSON fields, the `ss` column and process format, route authentication,
the crontab and timer shapes) and runs the sheet's own address parsing against the live gateway namespace.

WHAT IT NEVER DOES.
  * It changes nothing: no stop, start, restart, update, remove, copy, login, order or write of any kind.
    Every command it runs is checked against an allowlist first (`allowed()`); anything else raises before it runs.
  * The only requests it sends to the application are HTTP GETs, from inside the backend container.
  * It prints no secret, key, order id, account id, symbol or raw payload. Order data is reduced to
    counts, field presence and the distinct STATUS and ORDER-TYPE words. The report is safe to paste.

It refuses to run on a host that carries /etc/olbos/gateway-manual-start (Contabo).
It exits 1 if any check FAILS; WARN means "look at this by hand".
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter

MARKER = os.environ.get("OLBOS_GATEWAY_MANUAL_START_MARKER", "/etc/olbos/gateway-manual-start")
APP_DIR = os.environ.get("OLBOS_APP_DIR", "/opt/olbostrade")
WORK = os.environ.get("CUTOVER_WORK", "/root/cutover")
BACKEND, DB, GATEWAY = "olbostrade-backend", "olbostrade-db", "ibkr-gateway"
EXPECTED_SERVICES = {"backend", "frontend", "caddy", "olbostrade-db"}
ALLOWED_NETWORK_MEMBERS = {BACKEND, DB, GATEWAY}
BROKER_PORTS = ("4000", "4001")
ORDER_FIELDS = ("symbol", "action", "order_type", "quantity", "remaining", "stop_price", "limit_price", "tif", "status")
REQUIRED_FIELDS = ("symbol", "action", "order_type", "quantity", "remaining", "status")   # stop/limit price may be null by design
IDENTIFIER_FIELDS = ("order_id", "perm_id", "account", "client_id", "parent_id", "order_ref")
RESTING = {"PreSubmitted", "Submitted"}

# The only code ever executed inside the backend container: HTTP GETs, shape summaries only.
BACKEND_PROBE = r'''
import json, os, urllib.request, urllib.error
BASE = "http://127.0.0.1:8000"
KEY = os.environ.get("SECRET_KEY", "")
def get(path, keyed):
    req = urllib.request.Request(BASE + path, method="GET", headers={"X-Api-Key": KEY} if keyed else {})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:
        return type(e).__name__, None
out = {}
for name, path, keyed in (("health", "/health", False), ("open_orders", "/api/portfolio/open-orders", True),
                          ("execution_mode", "/api/trade-desk/execution-mode", True),
                          ("kill_switch", "/api/trade-desk/kill-switch", True),
                          ("pending", "/api/trade-desk/pending", True)):
    status, body = get(path, keyed)
    out[name] = {"status": status, "body": body}
print(json.dumps(out))
'''
LISTENER_CHECK = "grep -qi ':0FA2 .* 0A ' /proc/net/tcp /proc/net/tcp6"


# ---------------------------------------------------------------- the allowlist
_DENY = {"stop", "start", "restart", "kill", "rm", "update", "run", "create", "cp", "pause", "unpause", "rename",
         "up", "down", "build", "pull", "push", "login", "load", "import", "commit", "tag", "volume", "prune"}


def allowed(argv: list[str]) -> bool:
    """True only for the fixed read-only commands this collector uses."""
    if not argv:
        return False
    cmd, rest = argv[0], argv[1:]
    if cmd == "docker":
        if not rest:
            return False
        sub = rest[0]
        if sub in ("ps", "top"):
            return True
        if sub == "inspect":
            return not (set(rest) & _DENY)
        if sub == "logs":
            return len(rest) >= 2 and rest[-1] in (BACKEND, GATEWAY, DB)
        if sub == "network":
            return rest[:2] == ["network", "inspect"] or rest[:2] == ["network", "ls"]
        if sub == "exec":
            return rest == ["exec", "-i", BACKEND, "python3", "-"] or rest == ["exec", GATEWAY, "sh", "-c", LISTENER_CHECK]
        if sub == "compose":
            return "config" in rest and "--services" in rest and not (set(rest) & _DENY)
        return False
    if cmd == "nsenter":
        return (len(rest) >= 5 and rest[0] == "-t" and rest[1].isdigit() and rest[2] == "-n"
                and rest[3] == "ss" and not (set(rest) & _DENY))
    if cmd == "ss":
        return True
    if cmd == "crontab":
        return rest == ["-l"]
    if cmd == "systemctl":
        return rest[:1] == ["list-timers"]
    if cmd in ("who", "df"):
        return True
    return False


def _run(argv: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    if not allowed(argv):
        raise PermissionError("collector refused a command outside its read-only allowlist: " + " ".join(argv[:3]))
    return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=60)


# ---------------------------------------------------------------- parsing (the same rules as the cutover sheet's d2 script)
def normalise_peer(peer: str) -> str:
    """`[::ffff:8.17.22.31]:4001` or `8.17.22.31:4001` -> `8.17.22.31`, as d2-assert-session.sh does."""
    ip = peer.rsplit(":", 1)[0]
    ip = ip[1:] if ip.startswith("[") else ip
    ip = ip[:-1] if ip.endswith("]") else ip
    return ip[len("::ffff:"):] if ip.startswith("::ffff:") else ip


def parse_established(text: str) -> list[dict]:
    """`ss -Htnp state established ...` lines: Recv-Q Send-Q Local Peer [users:(("java",pid=..,fd=..))]."""
    rows = []
    for line in text.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        owner = re.search(r'users:\(\("([^"]+)"', parts[4]) if len(parts) > 4 else None
        peer = parts[3]
        rows.append({"ip": normalise_peer(peer), "port": peer.rsplit(":", 1)[-1], "owner": owner.group(1) if owner else None})
    return rows


def parse_listener(text: str) -> list[str | None]:
    """`ss -Htlnp 'sport = :4002'` -> the owning process names."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        owner = re.search(r'users:\(\("([^"]+)"', line)
        out.append(owner.group(1) if owner else None)
    return out


def summarise_open_orders(body: dict | None) -> dict:
    """Reduce the open-orders payload to shapes: no values that identify anything."""
    if not isinstance(body, dict):
        return {"shape": "not an object"}
    orders = body.get("orders") if isinstance(body.get("orders"), list) else []
    missing = Counter()
    types = {f: Counter() for f in ORDER_FIELDS}
    for o in orders:
        for f in REQUIRED_FIELDS:
            if o.get(f) in (None, ""):
                missing[f] += 1
        if o.get("order_type") in ("STP", "STP LMT") and not o.get("stop_price"):
            missing["stop_price"] += 1                     # a stop order must carry its trigger
        for f in ORDER_FIELDS:
            types[f][type(o.get(f)).__name__] += 1
    return {
        "top_level_keys": sorted(body),
        "order_count": len(orders),
        "fields_missing_or_empty": dict(missing),
        "field_types": {f: dict(c) for f, c in types.items() if c},
        "statuses": dict(Counter(str(o.get("status")) for o in orders)),
        "order_types": dict(Counter(str(o.get("order_type")) for o in orders)),
        "identifier_fields_present_in_payload_never_printed": sorted({k for o in orders for k in IDENTIFIER_FIELDS if k in o}),
        "source": body.get("source"),
        "unprotected_is_reliable": body.get("unprotected_is_reliable"),
        "positions_without_stop_count": len(body.get("positions_without_stop") or []),
    }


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


def collect(run=_run, which=shutil.which) -> Report:
    r = Report()
    # C00 tools
    for tool in ("docker", "nsenter", "ss", "python3", "sha256sum", "scp"):
        found = bool(which(tool))
        (r.passed if found else r.fail)("C00", f"tool {tool} {'present' if found else 'MISSING'}")

    # C01 containers: names and states only
    ps = run(["docker", "ps", "-a", "--format", "{{.Names}} {{.State}}"])
    if ps.returncode != 0 or not ps.stdout.strip():
        r.fail("C01", "docker did not answer; every later container check is unreliable")
        return r
    states = dict(line.split(None, 1) for line in ps.stdout.splitlines() if line.strip())
    for name in (BACKEND, DB, GATEWAY):
        (r.passed if states.get(name) == "running" else r.fail)("C01", f"container {name} state={states.get(name, 'ABSENT')}")
    others = sorted(n for n in states if n not in (BACKEND, DB, GATEWAY))
    r.info("C01", "other containers (names and states): " + ", ".join(f"{n}={states[n]}" for n in others))
    for kind in ("frontend", "caddy"):
        match = [n for n in states if kind in n]
        (r.passed if match else r.fail)("C01", f"a container whose name contains '{kind}' exists: {match or 'NONE'} "
                                               f"(a4-stop-backend.sh matches on this)")

    # C02 compose service names used by the sheet's `stop caddy frontend` and `stop backend`
    comp = run(["docker", "compose", "-f", os.path.join(APP_DIR, "docker-compose.hetzner.yml"), "--env-file",
                os.path.join(APP_DIR, "backend/.env.prod"), "config", "--services"])
    services = set(comp.stdout.split()) if comp.returncode == 0 else set()
    missing = sorted({"backend", "frontend", "caddy"} - services)
    (r.passed if not missing and comp.returncode == 0 else r.fail)("C02", f"compose services {sorted(services)}; "
                                                                     f"missing for the sheet: {missing or 'none'}")

    # C03 backend ports and networks (the a3b-exclude.sh assumptions)
    ports = run(["docker", "inspect", "-f", "{{json .NetworkSettings.Ports}}", BACKEND])
    try:
        bound = {k: v for k, v in (json.loads(ports.stdout) or {}).items() if v}
    except ValueError:
        bound = {"unparsed": True}
    (r.passed if not bound else r.fail)("C03", f"backend published ports: {sorted(bound) or 'none'}")
    nets = run(["docker", "inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}", BACKEND]).stdout.split()
    r.info("C03", f"backend networks: {nets}")
    for n in nets:
        members = run(["docker", "network", "inspect", "-f", "{{range .Containers}}{{.Name}} {{end}}", n]).stdout.split()
        strangers = sorted(set(members) - ALLOWED_NETWORK_MEMBERS)
        (r.passed if not strangers else r.warn)("C03", f"network {n}: members {sorted(members)}; not in the sheet's allowed set: {strangers or 'none'}")

    # C04 restart policy shape (d4-restore-automation.sh compares this JSON)
    pol = run(["docker", "inspect", "-f", "{{json .HostConfig.RestartPolicy}}", GATEWAY]).stdout.strip()
    try:
        keys = sorted(json.loads(pol))
    except ValueError:
        keys = []
    (r.passed if keys == ["MaximumRetryCount", "Name"] else r.fail)("C04", f"gateway restart-policy keys {keys}; value {pol or 'unreadable'}")

    # C05 crontab and timers (script names only)
    cron = run(["crontab", "-l"])
    names = sorted({os.path.basename(t) for line in cron.stdout.splitlines() if line.strip() and not line.startswith("#")
                    for t in line.split() if t.endswith(".sh")})
    (r.passed if cron.returncode == 0 else r.fail)("C05", f"crontab readable; scripts scheduled: {names}")
    (r.passed if "ibkr_watchdog.sh" in names else r.warn)("C05", "the watchdog line the sheet comments out (#CUTOVER#) is present")
    timers = run(["systemctl", "list-timers", "--all", "--no-legend"])
    units = sorted({t for line in timers.stdout.splitlines() for t in line.split() if t.endswith(".timer")})
    gw = [u for u in units if re.search("ibkr|gateway", u, re.I)]
    (r.passed if timers.returncode == 0 and not gw else r.fail)("C05", f"systemd timers readable={timers.returncode == 0}; gateway-related timers: {gw or 'none'}")

    # C06 application routes (GET only, from inside the backend container): status and shape only
    probe = run(["docker", "exec", "-i", BACKEND, "python3", "-"], stdin=BACKEND_PROBE)
    try:
        data = json.loads(probe.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        data = {}
        r.fail("C06", "the in-container GET probe produced no usable output")
    for name, entry in data.items():
        status = entry.get("status")
        (r.passed if status == 200 else r.fail)("C06", f"GET {name}: HTTP {status}" + ("" if status == 200 else
                                                                                       " (a 401 means the sheet's keyed calls need another route to authenticate)"))
    oo = summarise_open_orders((data.get("open_orders") or {}).get("body"))
    r.info("C06", "open-orders shape: " + json.dumps(oo, sort_keys=True))
    if oo.get("fields_missing_or_empty"):
        r.fail("C06", f"orders missing or empty fields the snapshot script requires: {oo['fields_missing_or_empty']}")
    elif oo.get("order_count"):
        r.passed("C06", "every order carries every field the snapshot script requires")
    odd_status = sorted(set(oo.get("statuses", {})) - RESTING)
    (r.passed if not odd_status else r.fail)("C06", f"order statuses {sorted(oo.get('statuses', {}))}; outside the sheet's resting set {sorted(RESTING)}: {odd_status or 'none'}")
    odd_type = sorted(set(oo.get("order_types", {})) - {"STP", "STP LMT"})
    (r.passed if not odd_type else r.fail)("C06", f"order types {sorted(oo.get('order_types', {}))}; the snapshot script rejects: {odd_type or 'none'}")
    mode = ((data.get("execution_mode") or {}).get("body") or {}).get("mode")
    r.info("C06", f"execution mode reads '{mode}' (a freeze would set 'manual'); kill switch engaged="
                  f"{((data.get('kill_switch') or {}).get('body') or {}).get('engaged')}")

    # C07 the gateway namespace: the sheet's `ss` parsing against the real lines
    pid_out = run(["docker", "inspect", "-f", "{{.State.Pid}}", GATEWAY]).stdout.strip()
    if pid_out.isdigit() and int(pid_out) > 1:
        listen = run(["nsenter", "-t", pid_out, "-n", "ss", "-Htlnp", "sport = :4002"])
        owners = parse_listener(listen.stdout)
        (r.passed if "java" in owners else r.fail)("C07", f"port 4002 listener owners {owners} (d2 requires 'java')")
        proc_check = run(["docker", "exec", GATEWAY, "sh", "-c", LISTENER_CHECK])
        (r.passed if proc_check.returncode == 0 else r.fail)("C07", "the :0FA2 (4002) listener is visible in /proc/net/tcp")
        est = run(["nsenter", "-t", pid_out, "-n", "ss", "-Htnp", "state", "established", "( dport = :4000 or dport = :4001 )"])
        rows = parse_established(est.stdout)
        r.info("C07", "established broker sessions (normalised): " + json.dumps(rows))
        (r.passed if any(x["owner"] == "java" and x["port"] in BROKER_PORTS for x in rows) else r.fail)(
            "C07", "at least one Java-owned session to port 4000 or 4001 parses")
        listfile = os.path.join(WORK, "expected-broker-ips.txt")
        if os.path.exists(listfile):
            verified = {l.strip() for l in open(listfile) if l.strip()}
            unmatched = sorted({x["ip"] for x in rows} - verified)
            (r.passed if rows and not unmatched else r.fail)("C07", f"live broker addresses not in expected-broker-ips.txt: {unmatched or 'none'} "
                                                                  f"(the file covers the existing Hetzner session: {not unmatched})")
        else:
            r.warn("C07", f"{listfile} does not exist yet; write it from the owner-verified G2 addresses, then re-run")
    else:
        r.fail("C07", "the gateway's PID is not readable; is the container running?")

    # C08 the gateway log: freshness only
    logs = run(["docker", "logs", "--since", "24h", GATEWAY])
    count = (logs.stdout + logs.stderr).count("Login has completed")
    (r.passed if count else r.warn)("C08", f"'Login has completed' appears {count} time(s) in the last 24h of gateway logs")

    # C09 host: sessions, for the owner-assisted exclusion check (counts only)
    who = run(["who"])
    r.info("C09", f"interactive login sessions on the host: {len([l for l in who.stdout.splitlines() if l.strip()])} "
                  f"(run `who -a` yourself to identify each; every one must be the owner or a known agent)")
    r.info("C09", "this report cannot prove no other caller can reach the API; that stays the owner's attestation")
    return r


def main() -> int:
    if os.path.exists(MARKER):
        print(f"refused: {MARKER} exists - this is the Contabo manual-start host; run this on Hetzner only.", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("refused: run as root (it needs nsenter into the gateway namespace).", file=sys.stderr)
        return 2
    report = collect()
    print("\n".join(report.lines))
    c = report.counts
    print(f"\nSUMMARY pass={c['PASS']} warn={c['WARN']} fail={c['FAIL']}")
    print("This report contains no secrets, keys, order or account identifiers, symbols or raw payloads. Nothing was changed.")
    return 1 if c["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
