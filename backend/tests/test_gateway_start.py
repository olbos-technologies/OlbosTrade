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
from test_gateway_startup_gate import CFG, CID_GW, CID_HOLD, GOOD_ENV, HOLD_FULL, UID, World, files, g  # noqa: E402

import gateway_start as gs  # noqa: E402  (deploy/contabo is on sys.path via the gate test import)

NOW = 1_800_000_000
GW_FULL = "a" * 64
HOLDER_NS, OTHER_NS = "net:[4026531840]", "net:[4026599999]"


@pytest.fixture(autouse=True)
def fake_seed_receipt(monkeypatch):
    # The separate verifier tests exercise real file reads. This scripted host has no Docker volume.
    monkeypatch.setattr(gs, "seed_verify", lambda read, cid: "1" * 64)



def make_readlink(**overrides):
    table = {"/proc/4242/ns/net": HOLDER_NS, "/proc/5555/ns/net": HOLDER_NS}
    table.update(overrides)

    def readlink(path):
        if path not in table:
            raise FileNotFoundError(path)
        return table[path]
    return readlink


def verified(w, f, readlink=None):
    bad, pinned = gs._verified(w, f, UID, os.lstat, readlink or make_readlink())
    assert not bad, bad
    return pinned


def write_activation(tmp_path, w, f, *, expires=NOW + 600, digest=None, mode=0o600, text=None):
    pinned = verified(w, f)
    path = tmp_path / "activation"
    path.write_text(text if text is not None else f"activate={digest or gs.activation_digest(pinned, expires)}\nexpires={expires}\n")
    os.chmod(path, mode)
    return str(path)


class Actor:
    """Recording fake for the two mutating commands. `after_start` / `after_stop` script what the daemon would report next."""
    def __init__(self, world=None, rc=0, after_start="running", stop_rc=0, after_stop="exited", on_start=None):
        self.calls, self.world, self.rc = [], world, rc
        self.after_start, self.stop_rc, self.after_stop, self.on_start = after_start, stop_rc, after_stop, on_start

    def __call__(self, argv):
        self.calls.append(argv[3:])
        w = self.world
        if argv[3] == "start":
            if w is not None and self.after_start:
                w.inspect[(CID_GW, "{{.State.Status}}")] = self.after_start
                w.inspect[(CID_GW, "{{.State.Pid}}")] = "5555" if self.after_start == "running" else "0"
                w.records[CID_GW]["State"] = (dict(Running=True, Status="running", Pid=5555, StartedAt="2026-12-26T01:00:00Z")
                                              if self.after_start == "running" else dict(Running=False, Status=self.after_start, Pid=0,
                                                                                         StartedAt="2026-12-26T01:00:00Z"))
            if self.on_start:
                self.on_start()
            return SimpleNamespace(returncode=self.rc, stdout="", stderr="")
        if w is not None and self.stop_rc == 0:
            w.inspect[(CID_GW, "{{.State.Status}}")] = self.after_stop
        return SimpleNamespace(returncode=self.stop_rc, stdout="", stderr="")


def run(tmp_path, w, f, act, *, execute=True, confirm=GW_FULL[:12], enabled=True, activation=None, clock=lambda: NOW, readlink=None, **kw):
    return gs.start(w, act, execute=execute, confirm=confirm, clock=clock, owner_uid=UID, enabled=enabled, sleep=lambda s: None,
                    activation_file=activation or str(tmp_path / "activation"), readlink=readlink or make_readlink(), **f, **kw)


class FullIdWorld(World):
    """Docker accepts a full id where the gate's scripted world keys on the short one."""
    def __call__(self, argv):
        if argv[:3] == g.DOCKER and argv[3:5] == ["inspect", "-f"] and len(argv[-1]) == 64:
            argv = argv[:-1] + [argv[-1][:12]]
        return super().__call__(argv)


def world(tmp_path):
    w = FullIdWorld(tmp_path)
    w.inspect[(CID_GW, "{{.State.Pid}}")] = "0"
    f = files(tmp_path, w)
    return w, f


def text(out):
    return "\n".join(out.lines)


text_of = text


def test_the_module_ships_disabled_and_the_gate_still_never_authorises():
    assert gs.START_ENABLED is False
    src = pathlib.Path(gs.__file__).read_text()
    assert re.search(r"(?m)^START_ENABLED = False\b", src)
    assert g.START_LABEL in g.gate.__code__.co_consts or "START_LABEL" in g.gate.__code__.co_names


def test_the_full_path_starts_exactly_the_verified_container_once_and_verifies_it(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "started_verified" and out.started, text(out)
    assert act.calls == [["start", GW_FULL]]


def test_a_dry_run_verifies_but_never_acts(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w)
    out = run(tmp_path, w, f, act, execute=False, activation=write_activation(tmp_path, w, f))
    assert out.status == "refused" and act.calls == [] and "DRY RUN" in text(out)


def test_disabled_in_this_revision_even_with_everything_else_valid(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w)
    out = gs.start(w, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID, readlink=make_readlink(),
                   activation_file=write_activation(tmp_path, w, f), **f)           # enabled=None -> START_ENABLED (False)
    assert out.status == "refused" and act.calls == [] and "disabled in this revision" in text(out)


def test_confirmation_must_match_the_verified_id(tmp_path):
    w, f = world(tmp_path)
    for confirm in ("", "bbbbbbbbbbbb", GW_FULL[:11], GW_FULL):
        act = Actor(w)
        out = run(tmp_path, w, f, act, confirm=confirm, activation=write_activation(tmp_path, w, f))
        assert out.status == "refused" and act.calls == [], confirm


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
    w, f = world(tmp_path)
    path = make(tmp_path, w, f)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path)
    assert out.status == "refused" and act.calls == []


def test_an_activation_file_that_is_a_symlink_or_foreign_owned_is_refused(tmp_path):
    w, f = world(tmp_path)
    real = write_activation(tmp_path, w, f)
    link = tmp_path / "link"
    link.symlink_to(real)
    act = Actor(w)
    assert run(tmp_path, w, f, act, activation=str(link)).status == "refused"
    assert gs._activation(real, UID + 1, os.lstat) == (None, None)
    assert gs._activation(real, UID, os.lstat)[0]
    assert act.calls == []


def test_the_activation_is_bound_to_every_verified_value_including_holder_pid_and_kernel_namespace(tmp_path):
    w, f = world(tmp_path)
    pinned = verified(w, f)
    base = gs.activation_digest(pinned, NOW + 5)
    assert gs.activation_digest(pinned, NOW + 6) != base
    assert {"holder_pid", "holder_netns"} <= set(gs.DIGEST_KEYS)
    for key in gs.DIGEST_KEYS:
        changed = dict(pinned, **{key: "x" + pinned[key]})
        assert gs.activation_digest(changed, NOW + 5) != base, key


def test_a_different_holder_kernel_namespace_or_pid_voids_the_activation(tmp_path):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path, readlink=make_readlink(**{"/proc/4242/ns/net": OTHER_NS}))
    assert out.status == "refused" and act.calls == [] and "does not bind" in text(out)
    out = run(tmp_path, w, f, act, activation=path, readlink=lambda p: (_ for _ in ()).throw(OSError()))   # unreadable namespace
    assert out.status == "refused" and act.calls == []
    w.inspect[(CID_HOLD, "{{.State.Pid}}")] = "4243"                                                         # a different holder process
    out = run(tmp_path, w, f, act, activation=path, readlink=make_readlink(**{"/proc/4243/ns/net": HOLDER_NS}))
    assert out.status == "refused" and act.calls == []


def test_every_gate_defect_blocks_a_start(tmp_path):
    defects = {
        "marker removed": lambda w, f: os.remove(f["marker"]),
        "gateway running": lambda w, f: w.inspect.__setitem__((CID_GW, "{{.State.Status}}"), "running"),
        "gateway privileged": lambda w, f: w.inspect.__setitem__((CID_GW, "{{.HostConfig.Privileged}}"), "true"),
        "wrong network": lambda w, f: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "host"),
        "restart policy": lambda w, f: w.inspect.__setitem__((CID_GW, "{{json .HostConfig.RestartPolicy}}"), json.dumps({"Name": "always"})),
        "holder unhealthy": lambda w, f: w.inspect.__setitem__(("b" * 12, "{{.State.Running}} {{.State.Health.Status}}"), "true unhealthy"),
        "policy drift": lambda w, f: setattr(w, "nft", {"nftables": [{"table": {"family": "inet", "name": "olbos_ibkr_guard", "handle": 1}}]}),
        "approval missing": lambda w, f: os.remove(f["start_approval"]),
        "docker unreadable": lambda w, f: setattr(w, "docker_ps_fails", True),
    }
    for name, defect in defects.items():
        w, f = world(tmp_path)
        path = write_activation(tmp_path, w, f)
        defect(w, f)
        act = Actor(w)
        out = run(tmp_path, w, f, act, activation=path)
        assert out.status == "refused" and act.calls == [], name


def test_drift_between_the_first_check_and_the_start_refuses(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    real, calls = g.gate_stable, {"n": 0}

    def drifting(*a, **k):
        res = real(*a, **k)
        calls["n"] += 1
        if calls["n"] == 2:                                   # the re-check immediately before acting
            res.pinned = dict(res.pinned, gateway_id="c" * 64)
        return res
    monkeypatch.setattr(gs.gate, "gate_stable", drifting)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path)
    assert calls["n"] == 2 and out.status == "refused" and act.calls == [] and "changed between" in text(out)
    calls["n"] = 0

    def failing(*a, **k):
        res = real(*a, **k)
        calls["n"] += 1
        if calls["n"] == 2:
            res.check("holder gone", False)
        return res
    monkeypatch.setattr(gs.gate, "gate_stable", failing)
    assert run(tmp_path, w, f, act, activation=path).status == "refused" and act.calls == []


def test_expiry_during_the_second_gate_pass_stops_the_start(tmp_path, monkeypatch):
    # The second verification can be slow: the clock is read again immediately before acting.
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f, expires=NOW + 60)
    ticks = {"t": NOW}
    real = g.gate_stable

    def slow(*a, **k):
        res = real(*a, **k)
        if ticks["second"]:
            ticks["t"] = NOW + 3600                            # an hour passes during the second pass
        return res
    ticks["second"] = False
    calls = {"n": 0}

    def counting(*a, **k):
        calls["n"] += 1
        ticks["second"] = calls["n"] >= 2
        return slow(*a, **k)
    monkeypatch.setattr(gs.gate, "gate_stable", counting)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path, clock=lambda: ticks["t"])
    assert out.status == "refused" and act.calls == [] and "immediately before the start" in text(out) and "expired" in text(out)


@pytest.mark.parametrize("how", ["revoked", "replaced", "loosened"])
def test_revocation_or_replacement_of_the_activation_during_the_second_pass_stops_the_start(tmp_path, monkeypatch, how):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    real, calls = g.gate_stable, {"n": 0}

    def tamper(*a, **k):
        res = real(*a, **k)
        calls["n"] += 1
        if calls["n"] == 2:
            if how == "revoked":
                os.remove(path)
            elif how == "replaced":
                pathlib.Path(path).write_text(f"activate={'f' * 64}\nexpires={NOW + 600}\n")
            else:
                os.chmod(path, 0o644)
        return res
    monkeypatch.setattr(gs.gate, "gate_stable", tamper)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path)
    assert out.status == "refused" and act.calls == [] and "immediately before the start" in text(out)


def test_the_holder_kernel_namespace_changing_between_the_passes_refuses(tmp_path):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    seen = {"n": 0}
    base = make_readlink()

    def flipping(p):
        if p == "/proc/4242/ns/net":
            seen["n"] += 1
            if seen["n"] >= 2:
                return OTHER_NS
        return base(p)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path, readlink=flipping)
    assert out.status == "refused" and act.calls == []


def test_a_clean_start_is_not_stopped(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "started_verified" and [c[0] for c in act.calls] == ["start"]


def test_a_failed_start_that_left_the_container_created_is_confirmed_and_reported(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, rc=1, after_start=None)                     # docker failed and the state is still `created`
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "start_failed" and act.calls == [["start", GW_FULL]] and not out.started


def test_a_start_timeout_that_actually_started_the_container_is_never_cleared(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, rc=124, after_start="running")              # the command "timed out" but the container is running
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "containment_unverified" and not out.started
    assert act.calls == [["start", GW_FULL], ["stop", GW_FULL]] and "outcome is ambiguous" in text(out) and "re-audit" in text(out)


@pytest.mark.parametrize("state_after", ["created", "running", "exited"])
def test_an_ambiguous_start_is_containment_unverified_whatever_one_observation_shows(tmp_path, state_after):
    # a daemon may still complete an in-flight start: no single read (not even `created`, or a confirmed stop) clears it
    w, f = world(tmp_path)
    act = Actor(w, rc=124, after_start=None, on_start=lambda: w.inspect.__setitem__((CID_GW, "{{.State.Status}}"), state_after))
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "containment_unverified" and not out.started and ["stop", GW_FULL] in act.calls


def test_a_start_that_raises_is_ambiguous_and_never_cleared_even_when_the_stop_is_confirmed(tmp_path):
    w, f = world(tmp_path)

    class Raising(Actor):
        def __call__(self, argv):
            if argv[3] == "start":
                self.calls.append(argv[3:])
                raise TimeoutError("ambiguous")
            return super().__call__(argv)
    act = Raising(w)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "containment_unverified" and "A stop was attempted" in text(out)


def test_a_delayed_completion_of_a_definite_failure_is_caught_by_the_second_read(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, rc=1, after_start=None)                     # daemon error, `created` on the first read...
    reads = {"n": 0}
    real = w.__call__

    def late(argv):
        if argv[:4] == g.DOCKER + ["inspect"] and argv[5] == "{{.State.Status}}" and argv[-1] == GW_FULL:
            reads["n"] += 1
            if reads["n"] == 2:                                # ...but it is running when read again after the settle delay
                w.inspect[(CID_GW, "{{.State.Status}}")] = "running"
                w.inspect[(CID_GW, "{{.State.Pid}}")] = "5555"
        return real(argv)
    out = gs.start(late, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID, enabled=True, sleep=lambda s: None,
                   activation_file=write_activation(tmp_path, w, f), readlink=make_readlink(), **f)
    assert reads["n"] >= 2 and out.status == "contained" and not out.started and ["stop", GW_FULL] in act.calls


def test_a_definite_failure_is_start_failed_only_after_two_matching_reads(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, rc=1, after_start=None)
    slept = []
    out = gs.start(w, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID, enabled=True, sleep=slept.append,
                   activation_file=write_activation(tmp_path, w, f), readlink=make_readlink(), **f)
    assert out.status == "start_failed" and slept == [gs.SETTLE_SECONDS] and act.calls == [["start", GW_FULL]]


def _third_pass(monkeypatch, mutate):
    """Run `mutate(res, world_state)` on the verification pass that follows the start (the third gate_stable call)."""
    real, calls = g.gate_stable, {"n": 0}

    def wrapper(*a, **k):
        res = real(*a, **k)
        calls["n"] += 1
        if calls["n"] == 3:
            mutate(res)
        return res
    monkeypatch.setattr(gs.gate, "gate_stable", wrapper)
    return calls


def test_a_transient_failure_the_gate_preserved_after_the_start_is_drift_and_is_contained(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    _third_pass(monkeypatch, lambda res: res.check("first pass failed: installed host policy fingerprint equals the approved one", False))
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path)
    assert out.status == "contained" and act.calls == [["start", GW_FULL], ["stop", GW_FULL]]


def test_only_the_expected_created_and_start_labels_and_their_first_pass_variants_are_tolerated(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)

    def expected(res):
        for label in ("gateway container is 'created' (never started)", g.START_LABEL):
            res.check("first pass failed: " + label, False)
            res.check(label, False)
    _third_pass(monkeypatch, expected)
    act = Actor(w)
    assert run(tmp_path, w, f, act, activation=path).status == "started_verified"


def test_the_process_exiting_during_the_after_pass_is_not_success(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)

    def die(res):
        w.inspect[(CID_GW, "{{.State.Status}}")] = "exited"
        w.inspect[(CID_GW, "{{.State.Pid}}")] = "0"
    _third_pass(monkeypatch, die)
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path)
    assert out.status == "exited_after_start" and not out.started and act.calls == [["start", GW_FULL]]


def test_a_pid_change_during_the_after_pass_is_contained(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    _third_pass(monkeypatch, lambda res: w.inspect.__setitem__((CID_GW, "{{.State.Pid}}"), "6666"))
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path, readlink=make_readlink(**{"/proc/6666/ns/net": HOLDER_NS}))
    assert out.status == "contained" and "process id changed" in text(out) and act.calls == [["start", GW_FULL], ["stop", GW_FULL]]


def test_the_namespace_is_read_again_after_the_last_pass_not_before(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    state = {"phase": "before"}
    base = make_readlink()

    def late_readlink(p):
        if p == "/proc/5555/ns/net" and state["phase"] == "after":
            return OTHER_NS                                     # the process moved namespaces during the after-pass
        return base(p)
    _third_pass(monkeypatch, lambda res: state.__setitem__("phase", "after"))
    act = Actor(w)
    out = run(tmp_path, w, f, act, activation=path, readlink=late_readlink)
    assert out.status == "contained" and "kernel network namespace" in text(out)


def test_an_unreadable_state_after_the_start_is_contained(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, after_start=None, on_start=lambda: w.inspect.pop((CID_GW, "{{.State.Status}}")))
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status in ("contained", "containment_unverified") and not out.started
    assert ["stop", GW_FULL] in act.calls


def test_a_container_that_exited_after_the_start_is_reported_as_stopped_and_is_not_success(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, after_start="exited")                       # for example the locked command, which exits at once
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "exited_after_start" and not out.started and act.calls == [["start", GW_FULL]]


def test_a_running_container_in_the_wrong_kernel_namespace_is_stopped_and_confirmed(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w)
    wrong = make_readlink(**{"/proc/5555/ns/net": OTHER_NS})   # HostConfig says container:<holder>, the process is elsewhere
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f), readlink=wrong)
    assert out.status == "contained" and act.calls == [["start", GW_FULL], ["stop", GW_FULL]] and "kernel network namespace" in text(out)


def test_a_running_container_whose_namespace_cannot_be_read_is_contained(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w)
    base = make_readlink()

    def unreadable(p):
        if p == "/proc/5555/ns/net":
            raise FileNotFoundError(p)
        return base(p)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f), readlink=unreadable)
    assert out.status == "contained" and not out.started


def test_state_change_after_the_start_stops_that_same_container(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, on_start=lambda: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "bridge"))
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "contained" and act.calls == [["start", GW_FULL], ["stop", GW_FULL]] and not out.started


def test_a_failed_stop_is_containment_unverified_and_never_success(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, stop_rc=124, on_start=lambda: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "bridge"))
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "containment_unverified" and not out.started and "possibly RUNNING" in text(out)
    assert act.calls == [["start", GW_FULL], ["stop", GW_FULL]]


def test_a_stop_that_returns_zero_but_leaves_the_container_running_is_unverified(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w, after_stop="running", on_start=lambda: w.inspect.__setitem__((CID_GW, "{{.HostConfig.NetworkMode}}"), "bridge"))
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert out.status == "containment_unverified" and not out.started


def test_an_exception_after_the_start_is_contained_and_never_escapes(tmp_path):
    w, f = world(tmp_path)
    act = Actor(w)
    base = make_readlink()
    calls = {"n": 0}

    def exploding(p):
        calls["n"] += 1
        if p == "/proc/5555/ns/net":
            raise RuntimeError("boom")                          # not an OSError: must still be contained
        return base(p)
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f), readlink=exploding)
    assert out.status in ("contained", "containment_unverified") and not out.started and "ERROR: RuntimeError" in text(out)
    assert ["stop", GW_FULL] in act.calls


def test_an_exception_before_any_action_is_reported_and_nothing_is_started(tmp_path):
    w, f = world(tmp_path)

    def broken(argv):
        raise RuntimeError("docker exploded")
    act = Actor(w)
    out = gs.start(broken, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID, enabled=True,
                   activation_file=str(tmp_path / "x"), readlink=make_readlink(), **f)
    assert out.status == "refused" and act.calls == [] and "ERROR: RuntimeError" in text(out)


def test_an_act_that_raises_is_contained_and_not_success(tmp_path):
    w, f = world(tmp_path)

    class Raising(Actor):
        def __call__(self, argv):
            if argv[3] == "start":
                self.calls.append(argv[3:])
                raise TimeoutError("ambiguous")
            return super().__call__(argv)
    act = Raising(w)
    w.inspect[(CID_GW, "{{.State.Status}}")] = "created"
    out = run(tmp_path, w, f, act, activation=write_activation(tmp_path, w, f))
    assert not out.started and out.status in ("contained", "containment_unverified")
    assert ["stop", GW_FULL] in act.calls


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


@pytest.mark.parametrize("status,code", [("started_verified", 0), ("refused", 1), ("start_failed", 1), ("exited_after_start", 1),
                                         ("contained", 1), ("containment_unverified", 1)])
def test_only_a_verified_running_start_exits_zero(tmp_path, monkeypatch, status, code):
    monkeypatch.setattr(gs.os, "geteuid", lambda: 0)
    monkeypatch.setattr(gs.gate, "locked", lambda: os.open(tmp_path / "lock", os.O_CREAT | os.O_RDWR))
    out = gs.Outcome()
    out.status = status
    monkeypatch.setattr(gs, "start", lambda **kw: out)
    assert gs.main([]) == code
    assert set(gs.STATUSES) >= {status}


def test_main_requires_root_and_the_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(gs.os, "geteuid", lambda: 1000)
    assert gs.main([]) == 2
    monkeypatch.setattr(gs.os, "geteuid", lambda: 0)
    monkeypatch.setattr(gs.gate, "locked", lambda: (_ for _ in ()).throw(gs.gate.GateBusy()))
    assert gs.main([]) == 2


def test_source_has_exactly_one_mutating_call_site_and_no_unlock_or_broker_code():
    src = pathlib.Path(gs.__file__).read_text()
    assert src.count("subprocess.run(") == 1
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    body = re.sub(r'"[^"\n]*"', '""', code.split('"""', 2)[2])      # code, with string literals (messages) blanked
    for banned in ("run.sh", "compose", "os.remove", "unlink", "rmtree", "write_text", "open(", "ib_insync", "kill_switch", "cancel"):
        assert banned not in body, banned


@pytest.mark.parametrize("how", ["timeout", "exception"])
def test_an_ambiguous_start_is_decided_before_any_state_read_and_survives_failing_reads(tmp_path, how):
    # review of #355: the ambiguity is carried regardless of what the daemon says afterwards, and no state read can precede the decision
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)

    class Act(Actor):
        def __call__(self, argv):
            if argv[3] == "start":
                self.calls.append(argv[3:])
                if how == "exception":
                    raise TimeoutError("ambiguous")
                return SimpleNamespace(returncode=124, stdout="", stderr="")
            return super().__call__(argv)
    act = Act(w)
    events = []
    real = w.__call__

    def flaky(argv):
        docker_inspect = argv[:3] == g.DOCKER and argv[3:5] == ["inspect", "-f"]
        started = any(c[0] == "start" for c in act.calls)
        stopped = any(c[0] == "stop" for c in act.calls)
        if docker_inspect and argv[-1] == GW_FULL and started:
            events.append("state-read-after-stop" if stopped else "state-read-before-stop")
            if not stopped:
                raise OSError("daemon unreachable")                 # the OLD code read state first: that read fails
        return real(argv[:-1] + [argv[-1][:12]] if docker_inspect and len(argv[-1]) == 64 else argv)
    out = gs.start(flaky, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID, enabled=True, sleep=lambda s: None,
                   activation_file=path, readlink=make_readlink(), **f)
    assert out.status == "containment_unverified" and not out.started, text(out)
    assert "state-read-before-stop" not in events                     # the decision does not depend on a read that can fail
    assert ["stop", GW_FULL] in act.calls


def test_ambiguous_start_with_a_failing_read_after_the_stop_is_unverified_too(tmp_path):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    act = Actor(w, rc=124, after_start=None)
    real = w.__call__

    def flaky(argv):
        docker_inspect = argv[:3] == g.DOCKER and argv[3:5] == ["inspect", "-f"]
        if docker_inspect and argv[-1] == GW_FULL and any(c[0] == "stop" for c in act.calls):
            raise OSError("daemon unreachable")
        return real(argv[:-1] + [argv[-1][:12]] if docker_inspect and len(argv[-1]) == 64 else argv)
    out = gs.start(flaky, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID, enabled=True, sleep=lambda s: None,
                   activation_file=path, readlink=make_readlink(), **f)
    assert out.status == "containment_unverified" and not out.started


def test_a_state_read_that_fails_without_ambiguity_still_contains_confirmed(tmp_path):
    # contrast: with a definite, successful start and a failing read the ordinary path applies (contained, not unverified)
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    act = Actor(w)
    real = w.__call__
    calls = {"n": 0}

    def flaky(argv):
        docker_inspect = argv[:3] == g.DOCKER and argv[3:5] == ["inspect", "-f"]
        if docker_inspect and argv[-1] == GW_FULL and any(c[0] == "start" for c in act.calls) and not any(c[0] == "stop" for c in act.calls):
            calls["n"] += 1
            raise OSError("daemon unreachable")
        return real(argv[:-1] + [argv[-1][:12]] if docker_inspect and len(argv[-1]) == 64 else argv)
    out = gs.start(flaky, act, execute=True, confirm=GW_FULL[:12], clock=lambda: NOW, owner_uid=UID, enabled=True, sleep=lambda s: None,
                   activation_file=path, readlink=make_readlink(), **f)
    assert calls["n"] >= 1 and out.status == "contained" and not out.started


def test_the_ambiguity_flag_survives_an_exception_in_the_containment_path_itself(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    act = Actor(w, rc=124, after_start=None)
    real, seen = gs._contain, []

    def exploding_once(out, read, act_, cid, why, unverified=False):
        seen.append(unverified)
        if len(seen) == 1:
            raise RuntimeError("containment path blew up")           # reaches the outer handler with the start still ambiguous
        return real(out, read, act_, cid, why, unverified=unverified)
    monkeypatch.setattr(gs, "_contain", exploding_once)
    out = run(tmp_path, w, f, act, activation=path)
    assert seen == [True, True] and out.status == "containment_unverified" and not out.started


def test_seed_missing_or_changed_between_prestart_passes_refuses(tmp_path, monkeypatch):
    w, f = world(tmp_path)
    path = write_activation(tmp_path, w, f)
    act = Actor(w)
    monkeypatch.setattr(gs, "seed_verify", lambda read, cid: None)
    assert run(tmp_path, w, f, act, activation=path).status == "refused"
    assert act.calls == []
    receipts = iter(["1" * 64, "2" * 64])
    seen = []
    def verify(read, cid):
        seen.append(cid)
        return next(receipts)
    monkeypatch.setattr(gs, "seed_verify", verify)
    out = run(tmp_path, w, f, act, activation=path)
    assert out.status == "refused" and act.calls == []
    assert seen == [GW_FULL, GW_FULL]


# ── drafting the two approvals nothing else can produce ──────────────────────

def _dirs(tmp_path):
    official, drafts = tmp_path / "official", tmp_path / "drafts"
    official.mkdir(mode=0o700), drafts.mkdir(mode=0o700)
    return official, drafts


def test_both_drafts_installed_by_the_owner_lead_to_a_start(tmp_path):
    """The whole chain with no hand-computed digest: draft start approval, install, draft activation, install, start."""
    w, f = reviewed_world(tmp_path)
    official, drafts = _dirs(tmp_path)
    approval, activation = official / "gateway-start-approved", official / "gateway-activation"
    kw = {k: v for k, v in f.items() if k != "start_approval"}
    out = gs.draft_start_approval(str(drafts / "approval"), w, owner_uid=UID, readlink=make_readlink(), approval_file=str(approval), **kw)
    assert out.status == "drafted" and not approval.exists(), text(out)
    os.link(drafts / "approval", approval)                                          # the owner's step
    kw["start_approval"] = str(approval)
    act = Actor(w)
    common = dict(clock=lambda: NOW, owner_uid=UID, readlink=make_readlink(), activation_file=str(activation), sleep=lambda s: None)
    drafted = gs.start(w, act, activation_draft=str(drafts / "activation"), minutes=10, **common, **kw)
    assert drafted.status == "drafted" and act.calls == [] and not activation.exists(), text(drafted)
    os.link(drafts / "activation", activation)                                      # the owner's step
    done = gs.start(w, act, execute=True, confirm=GW_FULL[:12], enabled=True, **common, **kw)
    assert done.status == "started_verified" and act.calls == [["start", GW_FULL]], text(done)


@pytest.mark.parametrize("why", ["already_approved", "another_check_fails", "exists", "official_dir"])
def test_the_start_approval_is_drafted_only_when_it_is_the_one_thing_missing(tmp_path, why):
    w, _ = world(tmp_path)
    f = files(tmp_path, w, approval=False)
    official, drafts = _dirs(tmp_path)
    path, approval = drafts / "approval", official / "gateway-start-approved"
    kw = {k: v for k, v in f.items() if k != "start_approval"}
    if why == "already_approved":
        approval = pathlib.Path(files(tmp_path, w)["start_approval"])
    elif why == "another_check_fails":
        os.remove(kw["marker"])
    elif why == "exists":
        path.write_text("mine")
    else:
        approval = drafts / "gateway-start-approved"
    out = gs.draft_start_approval(str(path), w, owner_uid=UID, readlink=make_readlink(), approval_file=str(approval), **kw)
    assert out.status == "refused", text(out)
    assert path.read_text() == "mine" if why == "exists" else not path.exists()


def test_an_activation_is_never_drafted_while_executing_or_with_a_failing_gate(tmp_path):
    w, f = world(tmp_path)
    official, drafts = _dirs(tmp_path)
    path = drafts / "activation"
    act = Actor(w)
    common = dict(clock=lambda: NOW, owner_uid=UID, readlink=make_readlink(), activation_file=str(official / "gateway-activation"),
                  activation_draft=str(path))
    assert gs.start(w, act, execute=True, enabled=True, **common, **f).status == "refused"
    os.remove(f["marker"])
    assert gs.start(w, act, **common, **f).status == "refused" and not path.exists() and act.calls == []


# ── a start approval is drafted only for the reviewed Gateway ────────────────

REVIEWED_ENV = GOOD_ENV + ["OPS4_HANDOVER_APPROVED=yes", "OPS4_START_UNLOCKED=yes"]


def reviewed_world(tmp_path, *, env=REVIEWED_ENV, user="1000:1000", cmd=None, entrypoint=None):
    w, _ = world(tmp_path)
    cmd = gs.reviewed_command() if cmd is None else cmd
    entrypoint = gs.REVIEWED_ENTRYPOINT if entrypoint is None else entrypoint
    w.inspect[(CID_GW, "{{json .Config.Entrypoint}}")] = json.dumps(entrypoint)
    w.inspect[(CID_GW, "{{json .Config.Cmd}}")] = json.dumps(cmd)
    w.inspect[(CID_GW, "{{json .Config.Env}}")] = json.dumps(env)
    w.inspect[(CID_GW, "{{json .Config}}")] = json.dumps(dict(CFG, Env=env, Entrypoint=entrypoint, Cmd=cmd, User=user))
    return w, files(tmp_path, w, approval=False)


def _draft_approval(tmp_path, w, f, approval):
    kw = {k: v for k, v in f.items() if k != "start_approval"}
    return gs.draft_start_approval(str(tmp_path / "drafts" / "approval"), w, owner_uid=UID, readlink=make_readlink(),
                                   approval_file=str(approval), **kw)


@pytest.mark.parametrize("change", [
    {"cmd": ["echo locked"]},                                                                   # any other command
    {"cmd": "locked"},                                                                          # the shipped lock
    {"entrypoint": ["/bin/bash", "-c"]},
    {"env": GOOD_ENV + ["OPS4_HANDOVER_APPROVED=yes"]},                                         # unlock flag missing
    {"env": REVIEWED_ENV + ["OPS4_START_UNLOCKED=yes"]},                                        # duplicated
    {"env": REVIEWED_ENV + ["OPS4_START_UNLOCKED=no"]},
    {"env": GOOD_ENV + ["OPS4_START_UNLOCKED=yes"]},                                            # handover flag missing
    {"user": "0"}, {"user": ""},
])
def test_no_start_approval_is_drafted_for_anything_but_the_reviewed_gateway(tmp_path, change):
    if change.get("cmd") == "locked":
        text = (gs.REVIEWED_OVERLAY.parent / "docker-compose.coolify.ibkr-isolated.yml").read_text()
        block = text.split("    command:\n      - |\n", 1)[1].split("    secrets:\n", 1)[0]
        change = {"cmd": ["".join(line[8:] + "\n" for line in block.splitlines()).replace("$$", "$")]}
        assert change["cmd"] != gs.reviewed_command()
    w, f = reviewed_world(tmp_path, **change)
    official, _drafts = _dirs(tmp_path)
    out = _draft_approval(tmp_path, w, f, official / "gateway-start-approved")
    assert out.status == "refused" and "not the reviewed Gateway" in text_of(out), text_of(out)
    assert not (tmp_path / "drafts" / "approval").exists()


def test_a_draft_shows_what_it_binds_without_the_account_name(tmp_path):
    w, f = reviewed_world(tmp_path, env=REVIEWED_ENV + ["TWS_USERID=synthetic-account-name"])
    official, _drafts = _dirs(tmp_path)
    out = _draft_approval(tmp_path, w, f, official / "gateway-start-approved")
    said = text_of(out)
    assert out.status == "drafted" and "command: " in said and "image: " in said and "synthetic-account-name" not in said, said


BINDING = g.gateway_path_checks.BINDING


@pytest.mark.parametrize("state,netns,ok", [
    (dict(Running=True, Status="running", Pid=5555), HOLDER_NS, True),
    (dict(Running=True, Status="running", Pid=5555), OTHER_NS, False),            # running, but outside the holder's namespace
    (dict(Running=True, Status="running", Pid=0), HOLDER_NS, False),
    (dict(Running=False, Status="exited", Pid=0), HOLDER_NS, False),
    (dict(Running=False, Status="created", Pid=0), HOLDER_NS, False),
])
def test_after_the_start_the_receipt_requires_a_gateway_running_in_the_holders_namespace(tmp_path, state, netns, ok):
    w, f = world(tmp_path)
    w.records[CID_GW]["State"] = dict(state, StartedAt="2026-12-26T01:00:00Z")
    base = f["path_readlink"]
    f["path_readlink"] = lambda p: (base("/proc/4242/ns/net") if netns == HOLDER_NS else netns) if "/5555/" in p else base(p)
    assert g.gate(w, owner_uid=UID, gateway_running=True, **f).results[BINDING] is ok
    assert g.gate(w, owner_uid=UID, **f).results[BINDING] is False                # every other check still needs a never-started Gateway
