#!/usr/bin/env python3
"""Turn paper trading on Contabo on or off. Run by the owner, as root, from a terminal.

``off`` deletes the approval file the backend reads before every write. It has no condition and is never refused: new writes stop at once,
nothing restarts, and orders already at the broker stay there. ``status`` only reads.

``on`` writes that file for the running backend container and at most 31 days. It is refused unless everything below holds at that moment:
the backend is the switchable kind and connected; the running Gateway is the owner's trading-capable one; the broker record is
authoritative for the expected paper account, every position has its stop and no order is an orphan; the mode is Manual; the kill switch
is not engaged; and market data arrives and is recent. It then needs the word TRADE typed at the terminal. Sign in first
(``a0-login.sh``): the checks use that session.

It cannot reach a live account: the backend honours the file only in paper mode, and the Gateway is started for paper only.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import time

import gateway_startup_gate as gate

MAX_DAYS = 31
MAX_QUOTE_AGE = 5 * 86400                                  # a long weekend; during the session see LIVE_QUOTE_AGE
LIVE_QUOTE_AGE = 1800
WRITES = "from app.broker.write_guard import writes_enabled; print('WRITES', writes_enabled())"
PROBE = r"""
import json, os, sys, time, urllib.request, httpx
account = sys.stdin.readline().strip()
head = {"Content-Type": "application/json", "X-Api-Key": os.environ["SECRET_KEY"], "Cookie": "olbos_session=" + open("/tmp/cutover-session").read().strip()}
local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def call(path, body=None):
    r = urllib.request.Request("http://127.0.0.1:8000" + path, data=None if body is None else json.dumps(body).encode(), headers=head, method="GET" if body is None else "POST")
    return json.load(local.open(r, timeout=60))
v = call("/api/risk/reconciliation/authoritative", {"expected_account": account, "attestation": None})
out = {"verdict": {k: v.get(k) for k in ("authoritative", "reasons", "positions", "resting_orders", "unprotected_positions", "orphan_orders")},
       "mode": call("/api/trade-desk/execution-mode").get("mode"), "kill": call("/api/trade-desk/kill-switch").get("engaged"),
       "connected": call("/health").get("broker_connected"), "quote": None}
try:
    m = httpx.get("https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=1d&interval=1d", headers={"User-Agent": "Mozilla/5.0"}, timeout=15).json()["chart"]["result"][0]["meta"]
    p = m["currentTradingPeriod"]["regular"]
    out["quote"] = {"price": m["regularMarketPrice"], "time": m["regularMarketTime"], "start": p["start"], "end": p["end"]}
except Exception as e:
    out["quote_error"] = type(e).__name__
print("PROBE " + json.dumps(out))
"""


class Refused(Exception):
    pass


def need(condition, why):
    if not condition:
        raise Refused(why)


def run(argv, stdin=None):
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, env=gate.SAFE_ENV, input=stdin)


def _inspect(name, runner):
    done = runner(gate.DOCKER + ["inspect", "--type", "container", name])
    try:
        doc = json.loads(done.stdout)[0] if done.returncode == 0 else None
    except (ValueError, IndexError):
        doc = None
    need(isinstance(doc, dict) and re.fullmatch(r"[0-9a-f]{64}", doc.get("Id", "")), f"{name}: the container could not be read")
    return doc


def _env(doc):
    pairs = [e.split("=", 1) for e in doc["Config"]["Env"]]
    need(len({k for k, _ in pairs}) == len(pairs), "a container setting is given twice")
    return dict(pairs)


def _writes(backend, runner):
    """What the backend itself says, in a new process with its own settings: True, False, or None when unreadable."""
    done = runner(gate.DOCKER + ["exec", backend, "python3", "-c", WRITES])
    found = re.findall(r"(?m)^WRITES (True|False)$", done.stdout or "") if done.returncode == 0 else []
    return found[0] == "True" if len(found) == 1 else None


def check_containers(backend, runner):
    """The running backend's full id, once both containers are the switchable kind."""
    doc = _inspect(backend, runner)
    env = _env(doc)
    need(doc["State"]["Status"] == "running", "the backend is not running")
    need(env.get("BROKER_WRITES_ENABLED") == "host-approval" and env.get("EXECUTION_ENABLED") == "true",
         "this backend cannot be switched on; it was deployed for watching only")
    need(env.get("IBKR_TRADING_MODE") == "paper" and doc["Config"].get("Hostname") == doc["Id"][:12], "the backend is not the expected paper backend")
    gateway = _inspect(gate.GATEWAY_NAME, runner)
    genv = _env(gateway)
    need(gateway["State"]["Status"] == "running", "the Gateway is not running")
    need(genv.get("TRADING_MODE") == "paper" and genv.get("READ_ONLY_API") == "no" and genv.get("OPS4_TRADING_CAPABLE") == "yes",
         "the Gateway was started for watching only; restart it with --trading-capable")
    return doc["Id"]


def check_probe(text, now):
    lines = [ln[6:] for ln in text.splitlines() if ln.startswith("PROBE ")]
    need(len(lines) == 1, "the backend did not answer the checks; sign in with a0-login.sh first")
    p = json.loads(lines[0])
    v, quote = p["verdict"], p["quote"]
    need(p["connected"] is True, "the backend is not connected to the broker")
    need(v["authoritative"] is True and v["reasons"] == [], "the broker record is not authoritative for that account")
    need(v["unprotected_positions"] == [], "a position has no full stop at the broker")
    need(v["orphan_orders"] == [], "an order at the broker belongs to no position")
    need(p["mode"] == "manual", "the mode is not Manual")
    need(p["kill"] is False, "the kill switch is engaged or unreadable")
    need(isinstance(quote, dict) and isinstance(quote["price"], (int, float)) and quote["price"] > 0, "market data does not arrive")
    age = now - quote["time"]
    limit = LIVE_QUOTE_AGE if quote["start"] + LIVE_QUOTE_AGE <= now <= quote["end"] else MAX_QUOTE_AGE
    need(-300 <= age <= limit, "market data is too old")
    return p


def turn_off(path=gate.TRADING_APPROVAL):
    try:
        os.unlink(path)
    except FileNotFoundError:
        return "trading was already off"
    return "trading is off"


def turn_on(backend, days, *, runner=run, ask=input, account=None, clock=time.time, path=gate.TRADING_APPROVAL, owner_uid=0, lstat=os.lstat,
            say=print):
    need(type(days) is int and 1 <= days <= MAX_DAYS, f"days must be 1 to {MAX_DAYS}")
    need(gate._trusted_dir(os.path.dirname(path), owner_uid, lstat), "the approval directory is not trusted")
    need(not os.path.lexists(path), "an approval already exists; turn trading off first")
    ident = check_containers(backend, runner)
    need(_writes(ident, runner) is False, "the backend does not report trading as off")
    done = runner(gate.DOCKER + ["exec", "-i", ident, "python3", "-c", PROBE], (account or getpass.getpass("IBKR paper account number: ")).strip() + "\n")
    p = check_probe(done.stdout if done.returncode == 0 else "", clock())
    v = p["verdict"]
    say(f"Paper account confirmed: {v['positions']} positions, every one with a stop; {v['resting_orders']} open orders; Manual mode; market data recent.")
    say(f"Typing TRADE lets OlbosTrade send orders to the PAPER account for {days} day(s), or until you turn it off.")
    need(ask("Type TRADE to continue: ").strip() == "TRADE", "not confirmed; nothing was changed")
    need(check_containers(backend, runner) == ident, "the backend changed during the checks")
    expires = int(clock()) + days * 86400
    temporary = f"{path}.{os.getpid()}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o444)              # the backend's unprivileged user must be able to read it
            handle.write(f"backend={ident}\nexpires={expires}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path, follow_symlinks=False)
    finally:
        os.unlink(temporary)
    if _writes(ident, runner) is not True:
        turn_off(path)
        raise Refused("the backend did not accept the approval, so it was removed again; trading is off")
    say("RESULT: trading_on until " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(expires)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=["status", "on", "off"])
    ap.add_argument("--backend", required=True, help="the production backend container's name")
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return 2
    try:
        if args.action == "off":                           # first and unconditional: no lock, no check, no container needed
            print(turn_off())
            now = _writes(args.backend, run)
            print({False: "RESULT: trading_off, confirmed by the backend", None: "RESULT: approval removed; the backend could not be asked",
                   True: "WARNING: the backend still reports trading as ON; stop the backend container"}[now])
            return 1 if now else 0
        if args.action == "status":
            print({True: "RESULT: trading_on", False: "RESULT: trading_off", None: "RESULT: unknown; the backend could not be asked"}[_writes(args.backend, run)])
            return 0
        need(sys.stdin.isatty(), "this needs a terminal")
        fd = gate.locked()
        try:
            turn_on(args.backend, args.days)
        finally:
            os.close(fd)
        return 0
    except Refused as exc:
        print(f"REFUSED: {exc}")
    except gate.GateBusy:
        print("REFUSED: another gateway tool is running")
    except Exception as exc:                               # noqa: BLE001 - never echo raw output: it can hold account details
        print(f"REFUSED: {type(exc).__name__}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
