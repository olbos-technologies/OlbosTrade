"""The owner's paper-trading switch: off is unconditional; on needs every condition, the typed word and the backend's own confirmation."""
from __future__ import annotations

import copy
import json
import os
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import gateway_startup_gate as gate
import trading_switch as sw

NOW = 1_800_000_000
OWN, GW = "ab12cd34ef56" + "0" * 52, "9" * 64
PROBE = {"verdict": {"authoritative": True, "reasons": [], "positions": 5, "resting_orders": 10, "unprotected_positions": [], "orphan_orders": []},
         "mode": "manual", "kill": False, "connected": True,
         "quote": {"price": 600.0, "time": NOW - 3600, "start": NOW - 90000, "end": NOW - 66600}}


class World:
    def __init__(self, tmp_path):
        self.path = str(tmp_path / "trading-approval")
        os.chmod(tmp_path, 0o755)
        self.docs = {
            "be": {"Id": OWN, "State": {"Status": "running"}, "Config": {"Hostname": OWN[:12], "Env": ["BROKER_WRITES_ENABLED=host-approval",
                   "EXECUTION_ENABLED=true", "IBKR_TRADING_MODE=paper"]}},
            gate.GATEWAY_NAME: {"Id": GW, "State": {"Status": "running"}, "Config": {"Env": ["TRADING_MODE=paper", "READ_ONLY_API=no", "OPS4_TRADING_CAPABLE=yes"]}}}
        self.probe, self.accepts, self.asked, self.said, self.stdin, self.before_word = copy.deepcopy(PROBE), True, [], [], None, None

    def run(self, argv, stdin=None):
        ok = lambda text: SimpleNamespace(returncode=0, stdout=text, stderr="")
        rest = argv[len(gate.DOCKER):]
        if rest[:3] == ["inspect", "--type", "container"]:
            doc = self.docs.get(rest[3])
            return ok(json.dumps([doc])) if doc else SimpleNamespace(returncode=1, stdout="", stderr="")
        if sw.WRITES in rest:
            return ok(f"noise\nWRITES {os.path.exists(self.path) and self.accepts}\n")
        assert rest[:3] == ["exec", "-i", OWN] and rest[-1] == sw.PROBE
        self.stdin = stdin
        return ok("noise\nPROBE " + json.dumps(self.probe) + "\n") if self.probe else SimpleNamespace(returncode=1, stdout="", stderr="x")

    def ask(self, prompt):
        self.asked.append(prompt)
        if self.before_word:
            self.before_word()
        return self.word

    word = "TRADE"

    def on(self, days=7):
        return sw.turn_on("be", days, runner=self.run, ask=self.ask, account="ACCOUNT", clock=lambda: NOW, path=self.path, owner_uid=os.geteuid(),
                          say=self.said.append)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_on_writes_exactly_what_the_backend_reads_and_off_removes_it(world, monkeypatch):
    world.on()
    assert open(world.path).read() == f"backend={OWN}\nexpires={NOW + 7 * 86400}\n"
    assert os.stat(world.path).st_mode & 0o777 == 0o444 and world.stdin == "ACCOUNT\n" and "trading_on" in world.said[-1]
    assert "ACCOUNT" not in " ".join(world.said)
    assert os.listdir(os.path.dirname(world.path)) == ["trading-approval"]
    from app.broker import write_guard as wg                     # the real reader accepts the real file
    for name, value in ((wg.ENV_FLAG, "host-approval"), (wg.ENV_MARKER_DIR, os.path.dirname(world.path)), ("IBKR_TRADING_MODE", "paper")):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(wg, "_APPROVAL_OWNER", os.geteuid())
    monkeypatch.setattr(wg.socket, "gethostname", lambda: OWN[:12])
    monkeypatch.setattr(wg.time, "time", lambda: NOW)
    assert wg.writes_enabled() is True
    assert sw.turn_off(world.path) == "trading is off" and wg.writes_enabled() is False
    assert sw.turn_off(world.path) == "trading was already off"


def env(world, name, old, new):
    settings = world.docs[name]["Config"]["Env"]
    settings[settings.index(old)] = new


CONDITIONS = {
    "watching-only backend": lambda w: env(w, "be", "BROKER_WRITES_ENABLED=host-approval", "BROKER_WRITES_ENABLED=false"),
    "ungated backend": lambda w: env(w, "be", "BROKER_WRITES_ENABLED=host-approval", "BROKER_WRITES_ENABLED=true"),
    "execution off": lambda w: env(w, "be", "EXECUTION_ENABLED=true", "EXECUTION_ENABLED=false"),
    "live backend": lambda w: env(w, "be", "IBKR_TRADING_MODE=paper", "IBKR_TRADING_MODE=live"),
    "setting given twice": lambda w: w.docs["be"]["Config"]["Env"].append("IBKR_TRADING_MODE=paper"),
    "renamed host": lambda w: w.docs["be"]["Config"].update(Hostname="backend"),
    "backend stopped": lambda w: w.docs["be"]["State"].update(Status="exited"),
    "no gateway": lambda w: w.docs.pop(gate.GATEWAY_NAME),
    "gateway stopped": lambda w: w.docs[gate.GATEWAY_NAME]["State"].update(Status="exited"),
    "read-only gateway": lambda w: env(w, gate.GATEWAY_NAME, "READ_ONLY_API=no", "READ_ONLY_API=yes"),
    "live gateway": lambda w: env(w, gate.GATEWAY_NAME, "TRADING_MODE=paper", "TRADING_MODE=live"),
    "gateway not chosen": lambda w: env(w, gate.GATEWAY_NAME, "OPS4_TRADING_CAPABLE=yes", "OPS4_TRADING_CAPABLE=no"),
    "probe failed": lambda w: setattr(w, "probe", None),
    "disconnected": lambda w: w.probe.update(connected=False),
    "not authoritative": lambda w: w.probe["verdict"].update(authoritative=False),
    "reasons": lambda w: w.probe["verdict"].update(reasons=["x"]),
    "unprotected": lambda w: w.probe["verdict"].update(unprotected_positions=["X"]),
    "unknown protection": lambda w: w.probe["verdict"].update(unprotected_positions=None),
    "orphan": lambda w: w.probe["verdict"].update(orphan_orders=[1]),
    "autopilot": lambda w: w.probe.update(mode="autopilot"),
    "kill switch": lambda w: w.probe.update(kill=True),
    "kill unreadable": lambda w: w.probe.update(kill=None),
    "no quote": lambda w: w.probe.update(quote=None),
    "zero price": lambda w: w.probe["quote"].update(price=0),
    "old quote": lambda w: w.probe["quote"].update(time=NOW - 6 * 86400),
    "future quote": lambda w: w.probe["quote"].update(time=NOW + 3600),
    "stale during the session": lambda w: w.probe["quote"].update(start=NOW - 7200, end=NOW + 7200, time=NOW - 3600),
    "wrong word": lambda w: setattr(w, "word", "trade"),
    "backend replaced while asking": lambda w: setattr(w, "before_word", lambda: w.docs["be"].update(Id="c" * 64)),
    "backend does not accept": lambda w: setattr(w, "accepts", False),
}


@pytest.mark.parametrize("name", CONDITIONS)
def test_any_unmet_condition_leaves_trading_off(world, name):
    CONDITIONS[name](world)
    with pytest.raises(sw.Refused):
        world.on()
    assert os.listdir(os.path.dirname(world.path)) == []


def test_an_existing_approval_a_bad_period_or_an_untrusted_directory_is_refused(world, tmp_path):
    for days in (0, 32, True, 1.5):
        with pytest.raises(sw.Refused):
            world.on(days)
    os.chmod(tmp_path, 0o777)
    with pytest.raises(sw.Refused):
        world.on()
    os.chmod(tmp_path, 0o755)
    pathlib.Path(world.path).write_text("anything")
    with pytest.raises(sw.Refused):
        world.on()
    assert pathlib.Path(world.path).read_text() == "anything" and world.asked == []


def test_a_fresh_quote_is_accepted_during_the_session_and_the_first_half_hour_allows_yesterdays(world):
    world.probe["quote"].update(start=NOW - 7200, end=NOW + 7200, time=NOW - 60)
    world.on()
    sw.turn_off(world.path)
    world.probe["quote"].update(start=NOW - 600, end=NOW + 7200, time=NOW - 66000)
    world.on()


def test_off_needs_no_container_lock_or_check():
    text = pathlib.Path(sw.__file__).read_text()
    branch = text[text.index('if args.action == "off"'):text.index('if args.action == "status"')]
    assert branch.index("turn_off()") < branch.index("_writes(") and "need(" not in branch and "locked" not in branch


@pytest.mark.parametrize("flags,approval,ok", [
    (("false", "false"), False, True), (("false", "false"), True, True), (("host-approval", "true"), False, True), (("host-approval", "true"), True, False),
    (("host-approval", "false"), False, False), (("true", "true"), False, False), (("false", "true"), False, False), (("true", "false"), False, False)])
def test_the_host_tools_accept_a_switchable_backend_only_while_no_approval_exists(monkeypatch, tmp_path, flags, approval, ok):
    path = tmp_path / "trading-approval"
    monkeypatch.setattr(gate, "TRADING_APPROVAL", str(path))
    if approval:
        path.write_text("even a malformed one")
    env = [f"BROKER_WRITES_ENABLED={flags[0]}", f"EXECUTION_ENABLED={flags[1]}", "OTHER=1"]
    assert gate.backend_watch_only(env) is ok
    assert gate.backend_watch_only(env + ["EXECUTION_ENABLED=" + flags[1]]) is False and gate.backend_watch_only(env[1:]) is False
    assert gate.backend_watch_only(None) is False


def test_an_unreadable_approval_path_counts_as_on(monkeypatch):
    def lstat(_):
        raise PermissionError
    assert gate.backend_watch_only(["BROKER_WRITES_ENABLED=host-approval", "EXECUTION_ENABLED=true"], lstat) is False
