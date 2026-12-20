"""G4 fail-closed gateway start (deploy/contabo/gateway_start.py). Every refusal path, and the one narrow success path, driven with
a scripted host (the gate's own test World); the mutating action is a recording fake, so nothing real is ever started."""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_gateway_startup_gate import CID_GW, HOLD_FULL, UID, World, files, g  # noqa: E402

import gateway_start as gs  # noqa: E402  (deploy/contabo is on sys.path via the gate test import)

NOW = 1_800_000_000
GW_FULL = "a" * 64


def gate_kw(f):
    return {k: v for k, v in f.items()}


def verified(w, f):
    res = g.gate_stable(w, **f, owner_uid=UID)
    assert not gs._problems(res), gs._problems(res)
    return dict(res.pinned)


def write_activation(tmp_path, w, f, *, expires=NOW + 600, digest=None, mode=0o600, text=None):
    pinned = verified(w, f)
    path = tmp_path / "activation"
    path.write_text(text if text is not None else f"activate={digest or gs.activation_digest(pinned, expires)}\nexpires={expires}\n")
    os.chmod(path, mode)
    return str(path)


class Actor:
    def __init__(self, world=None, rc=0):
        self.calls, self.world, self.rc = [], world, rc

    def __call__(self, argv):
        self.calls.append(argv[3:])
        if self.world is not None and argv[3] == "start":
            self.world.inspect[(CID_GW, "{{.State.Status}}")] = "running"
        return SimpleNamespace(returncode=self.rc, stdout="", stderr="")


def run(tmp_path, w, f, act, *, execute=True, confirm=GW_FULL[:12], enabled=True, activation=None, clock=lambda: NOW, **kw):
    return gs.start(w, act, execute=execute, confirm=confirm, clock=clock, owner_uid=UID, enabled=enabled,
                    activation_file=activation or str(tmp_path / "activation"), **f, **kw)


def text(out):
    return "\n".join(out.lines)


def test_the_module_ships_disabled_and_the_gate_still_never_authorises():
    assert gs.START_ENABLED is False
    src = pathlib.Path(gs.__file__).read_text()
    assert re.search(r"(?m)^START_ENABLED = False\b", src)
    assert g.START_LABEL in g.gate.__code__.co_consts or "START_LABEL" in g.gate.__code__.co_names


def test_the_full_path_starts_exactly_the_verified_container_once(tmp_path):
    w, = (World(tmp_path),)
    f = files(tmp_path, w)
    act = Actor(w)
    path = write_activation(tmp_path, w, f)
    out = run(tmp_path, w, f, act, activation=path)
    assert out.started, text(out)
    assert act.calls == [["start", GW_FULL]]


def test_a_dry_run_verifies_but_never_acts(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    act = Actor(w)
    out = run(tmp_path, w, f, act, execute=False, activation=write_activation(tmp_path, w, f))
    assert not out.started and act.calls == [] and "DRY RUN" in text(out)


def test_disabled_in_this_revision_even_with_everything_else_valid(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    act = Actor(w)
    out = gs.start(w, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID,
                   activation_file=write_activation(tmp_path, w, f), **f)           # enabled=None -> START_ENABLED (False)
    assert not out.started and act.calls == [] and "disabled in this revision" in text(out)


def test_confirmation_must_match_the_verified_id(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    for confirm in ("", "bbbbbbbbbbbb", GW_FULL[:11], GW_FULL):
        act = Actor(w)
        out = run(tmp_path, w, f, act, confirm=confirm, activation=write_activation(tmp_path, w, f))
        assert not out.started and act.calls == [], confirm


@pytest.mark.parametrize("make", [
    lambda t, w, f: str(t / "missing"),
    lambda t, w, f: write_activation(t, w, f, expires=NOW - 1),
    lambda t, w, f: write_activation(t, w, f, expires=NOW),
    lambda t, w, f: write_activation(t, w, f, expires=NOW + gs.MAX_VALIDITY_SECONDS + 1),
    lambda t, w, f: write_activation(t, w, f, digest="0" * 64),
    lambda t, w, f: write_activation(t, w, f, digest="ABC"),
    lambda t, w, f: write_activation(t, w, f, mode=0o644),
    lambda t, w, f: write_activation(t, w, f, mode=0o640),
    lambda t, w, f: write_activation(t, w, f, text="activate=" + "a" * 64 + "\n"),
    lambda t, w, f: write_activation(t, w, f, text="expires=1\nactivate=" + "a" * 64 + "\n"),
    lambda t, w, f: write_activation(t, w, f, text=f"activate={'a'*64}\nexpires=0{NOW}\n"),
    lambda t, w, f: write_activation(t, w, f, text=f"activate={'a'*64}\nexpires=x\n"),
    lambda t, w, f: write_activation(t, w, f, text=""),
])
def test_a_missing_expired_malformed_or_exposed_activation_never_starts(tmp_path, make):
    w = World(tmp_path)
    f = files(tmp_path, w)
    path = make(tmp_path, w, f)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path)
    assert not out.started and act.calls == []


def test_an_activation_file_that_is_a_symlink_or_foreign_owned_is_refused(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    real = write_activation(tmp_path, w, f)
    link = tmp_path / "link"
    link.symlink_to(real)
    act = Actor(w)
    assert not run(tmp_path, w, f, act, activation=str(link)).started
    assert gs._activation(real, UID + 1, os.lstat) == (None, None)
    assert gs._activation(real, UID, os.lstat)[0]
    assert act.calls == []


def test_the_activation_is_bound_to_every_verified_value(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    pinned = verified(w, f)
    base = gs.activation_digest(pinned, NOW + 5)
    assert gs.activation_digest(pinned, NOW + 6) != base
    for key in ("gateway_id", "holder_id", "installed_host", "installed_namespace", "gateway_cfg", "holder_cfg", "command"):
        changed = dict(pinned, **{key: "x" + pinned[key]})
        assert gs.activation_digest(changed, NOW + 5) != base, key


def test_every_gate_defect_blocks_a_start(tmp_path):
    defects = {
        "marker removed": lambda w, f: os.remove(f["marker"]),
        "gateway running": lambda w, f: w.inspect.__setitem__((CID_GW, "{{.State.Status}}"), "running"),
        "gateway privileged": lambda w, f: w.inspect.__setitem__((CID_GW, "{{.HostConfig.Privileged}}"), "true"),
        "wrong network": lambda w, f: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "host"),
        "restart policy": lambda w, f: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.RestartPolicy}}"), json.dumps({"Name": "always"})),
        "holder unhealthy": lambda w, f: w.inspect.__setitem__((pathlib.Path and "b" * 12, "{{.State.Running}} {{.State.Health.Status}}"), "true unhealthy"),
        "policy drift": lambda w, f: setattr(w, "nft", {"nftables": [{"table": {"family": "inet", "name": "olbos_ibkr_guard", "handle": 1}}]}),
        "approval missing": lambda w, f: os.remove(f["start_approval"]),
        "docker unreadable": lambda w, f: setattr(w, "docker_ps_fails", True),
    }
    for name, defect in defects.items():
        w = World(tmp_path / name.replace(" ", "_")) if False else World(tmp_path)
        f = files(tmp_path, w)
        path = write_activation(tmp_path, w, f)
        defect(w, f)
        act = Actor(w)
        out = run(tmp_path, w, f, act, activation=path)
        assert not out.started and act.calls == [], name


def test_drift_between_the_first_check_and_the_start_refuses(tmp_path, monkeypatch):
    w = World(tmp_path)
    f = files(tmp_path, w)
    path = write_activation(tmp_path, w, f)
    real = g.gate_stable
    calls = {"n": 0}

    def drifting(*a, **k):
        res = real(*a, **k)
        calls["n"] += 1
        if calls["n"] == 2:                                   # the re-check immediately before acting
            res.pinned = dict(res.pinned, gateway_id="c" * 64)
        return res
    monkeypatch.setattr(gs.gate, "gate_stable", drifting)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path)
    assert calls["n"] == 2 and not out.started and act.calls == [] and "changed between" in text(out)
    # a failing re-check (not just a changed id) refuses as well
    calls["n"] = 0

    def failing(*a, **k):
        res = real(*a, **k)
        calls["n"] += 1
        if calls["n"] == 2:
            res.check("holder gone", False)
        return res
    monkeypatch.setattr(gs.gate, "gate_stable", failing)
    out = run(tmp_path, w, f, act, activation=path)
    assert not out.started and act.calls == []


def test_a_failed_docker_start_is_reported_and_not_contained_as_started(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    act = Actor(w, rc=1)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert not out.started and act.calls == [["start", GW_FULL]] and "START FAILED" in text(out)


def test_state_change_after_the_start_stops_that_same_container(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)

    class Moving(Actor):
        def __call__(self, argv):
            res = super().__call__(argv)
            if argv[3] == "start":
                w.inspect[(CID_GW, "{{.HostConfig.NetworkMode}}")] = "bridge"
            return res
    act = Moving(w)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.started and act.calls == [["start", GW_FULL], ["stop", GW_FULL]] and "CONTAINED" in text(out)


def test_a_clean_start_is_not_stopped(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.started and [c[0] for c in act.calls] == ["start"] and "CONTAINED" not in text(out)


def test_only_start_and_stop_on_a_full_id_can_be_executed():
    ok = g.DOCKER + ["start", GW_FULL]
    for bad in (g.DOCKER + ["start", GW_FULL[:12]], g.DOCKER + ["start", "g" * 64], g.DOCKER + ["rm", "-f", GW_FULL],
                g.DOCKER + ["exec", GW_FULL, "sh"], g.DOCKER + ["start", GW_FULL, "--attach"], ["docker", "start", GW_FULL], g.DOCKER + ["run", "x"], []):
        with pytest.raises(PermissionError):
            gs._act(bad)
    import subprocess
    from unittest.mock import patch
    with patch.object(gs.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run_:
        gs._act(ok)
        assert run_.call_args.args[0] == ok and run_.call_args.kwargs["env"] == g.SAFE_ENV
    with patch.object(gs.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
        assert gs._act(ok).returncode == 124


def test_main_requires_root_and_the_lock_and_never_starts_when_disabled(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gs.os, "geteuid", lambda: 1000)
    assert gs.main([]) == 2
    monkeypatch.setattr(gs.os, "geteuid", lambda: 0)
    monkeypatch.setattr(gs.gate, "locked", lambda: (_ for _ in ()).throw(gs.gate.GateBusy()))
    assert gs.main([]) == 2
    monkeypatch.setattr(gs.gate, "locked", lambda: os.open(tmp_path / "lock", os.O_CREAT | os.O_RDWR))
    out = gs.Outcome()
    out.say("x")
    monkeypatch.setattr(gs, "start", lambda **kw: out)
    assert gs.main(["--execute", "--confirm", "abc"]) == 1
    out.started = True
    assert gs.main([]) == 0


def test_source_has_exactly_one_mutating_call_site_and_no_unlock_or_broker_code():
    src = pathlib.Path(gs.__file__).read_text()
    assert src.count("subprocess.run(") == 1
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    for banned in ("run.sh", "compose", "os.remove", "unlink", "rmtree", "write_text", "open(", "ib_insync", "kill_switch", "cancel"):
        assert banned not in code.split('"""', 2)[2], banned
