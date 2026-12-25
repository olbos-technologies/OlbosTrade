"""The rehearsal harness's safety properties. The rehearsal itself runs only on a throwaway runner (CI).

These drive the guard, the daemon ownership check, the gate matrix and the probe codes with fakes: each case is a way the
harness could damage a host or report success it had not earned.
"""
import pathlib
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import rehearsal_harness as r  # noqa: E402

HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
PRIVATE = "36 35 0:31 / / rw,relatime - ext4 /dev/root rw\n40 36 0:25 / /run rw - tmpfs tmpfs rw\n"


def guarded(tmp_path, *, euid=0, private_ns=True, env=HOSTED, mounts=PRIVATE, links='[{"ifname":"lo"}]', state=(), var_run="/run"):
    with mock.patch.object(r.os, "geteuid", return_value=euid), \
            mock.patch.object(r.os, "readlink", side_effect=lambda p: p if private_ns else "same"), \
            mock.patch.dict(r.os.environ, env, clear=True), \
            mock.patch.object(r, "read_mountinfo", return_value=mounts), \
            mock.patch.object(r, "sh", return_value=SimpleNamespace(stdout=links)), \
            mock.patch.object(r.os.path, "realpath", return_value=var_run), \
            mock.patch.object(r, "OVERLAID", ()), mock.patch.object(r, "HOST_STATE", state), \
            mock.patch.object(r, "DRAFTS", tmp_path / "drafts"):
        r.require_disposable()


def test_the_guard_refuses_each_unsafe_machine(tmp_path):
    guarded(tmp_path)
    shared = "36 35 0:31 / / rw,relatime shared:1 - ext4 /dev/root rw\n"
    for kwargs in (dict(euid=1000), dict(private_ns=False), dict(env={}), dict(env={"OLBOS_REHEARSAL_DISPOSABLE": "1"}),
                   dict(env={**HOSTED, "RUNNER_ENVIRONMENT": "self-hosted"}), dict(mounts=shared),
                   dict(links='[{"ifname":"lo"},{"ifname":"eth0"}]'), dict(var_run="/var/run")):
        with pytest.raises(RuntimeError):
            guarded(tmp_path, **kwargs)


def test_existing_or_linked_host_state_is_refused_and_left_alone(tmp_path):
    state = tmp_path / "olbos"
    state.mkdir()
    guarded(tmp_path, state=(state,))                        # empty is tolerated: it is only ever touched in an overlay
    sentinel = state / "gateway-manual-start"
    sentinel.write_text("real")
    mode = state.stat().st_mode
    with pytest.raises(RuntimeError, match="already has Olbos state"):
        guarded(tmp_path, state=(state,))
    assert sentinel.read_text() == "real" and state.stat().st_mode == mode
    dangling = tmp_path / "link"
    dangling.symlink_to(tmp_path / "nowhere")
    with pytest.raises(RuntimeError, match="symbolic link"):
        guarded(tmp_path, state=(dangling,))


def test_the_harness_never_deletes_from_the_host():
    source = (r.SOURCE / "rehearsal_harness.py").read_text()
    for banned in ("rmtree(", "shutil.rmtree", ".glob(\"olbos-rehearsal", "rm -rf"):
        assert banned not in source, banned
    assert source.index('"overlay"') > source.index('"tmpfs", "/run"')      # scratch first, then copy-on-write over it


def test_optimised_python_is_refused():
    done = subprocess.run([sys.executable, "-O", "-c",
                           f"import sys; sys.path.insert(0, {str(r.SOURCE)!r}); import rehearsal_harness as h; h.require_disposable()"],
                          capture_output=True, text=True)
    assert done.returncode != 0 and "optimisation" in done.stderr
    assert "assert " not in (r.SOURCE / "rehearsal_harness.py").read_text().replace("# ", "")


def test_docker_is_only_ever_addressed_at_our_socket_with_a_clean_environment(monkeypatch):
    for name, value in (("DOCKER_HOST", "tcp://10.0.0.1:2375"), ("DOCKER_CONTEXT", "prod"), ("DOCKER_CONFIG", "/root/.docker")):
        monkeypatch.setenv(name, value)
    seen = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    with mock.patch.object(r.subprocess, "run", run):
        r.docker("ps")
    argv, env = seen[0]
    assert argv[:3] == ("docker", "--host", r.SOCKET) and "DOCKER_HOST" not in env and "DOCKER_CONTEXT" not in env
    assert env["DOCKER_CONFIG"].startswith(str(r.WORK))
    source = (r.SOURCE / "rehearsal_harness.py").read_text()
    assert 'sh("docker"' not in source and "| docker import" not in source


@pytest.mark.parametrize("root,pid,poll", [("/var/lib/docker", "7", None), ("ours", "999", None), ("ours", "7", 1)])
def test_a_daemon_that_is_not_ours_is_never_accepted(tmp_path, root, pid, poll):
    daemon = r.Daemon()
    daemon.proc = SimpleNamespace(pid=7, poll=lambda: poll)
    with mock.patch.object(r, "WORK", tmp_path), \
            mock.patch.object(r, "docker", return_value=str(tmp_path / "docker") if root == "ours" else root):
        (tmp_path / "docker.pid").write_text(pid)
        with pytest.raises(AssertionError):
            daemon.require_own()
    assert daemon.verified is False


def transcript(failures, *, drop=(), extra=(), verdict=True):
    lines = [f"[{'FAIL' if label in failures else 'PASS'}] {label}" + (" (4 failing)" if label == r.ALL_CHECKS[0] else "")
             for label in r.ALL_CHECKS if label not in drop]
    return "\n".join(lines + list(extra) + ([r.VERDICT + " nothing"] if verdict else []))


def test_the_gate_matrix_needs_every_check_once_with_its_status():
    want = r.SYNTHETIC_FAILURES
    r.check_gate(transcript(want), 1, want)
    bad = [transcript(want, verdict=False), transcript(want, extra=["[PASS] a new check nobody listed"]),
           transcript(want, extra=[f"[PASS] {r.BINDING}"]), transcript(want, extra=["[FAIL]broken line"]), ""]
    for label in r.ALL_CHECKS:
        bad.append(transcript(want, drop=(label,)))                                     # removed
        bad.append(transcript(want ^ {label}))                                          # flipped either way
        bad.append(transcript(want).replace(label, label + "x", 1))                     # renamed
    for text in bad:
        with pytest.raises(AssertionError):
            r.check_gate(text, 1, want)
    for code in (0, 2):
        with pytest.raises(AssertionError):
            r.check_gate(transcript(want), code, want)


def test_the_gate_matrix_matches_the_real_gate_labels():
    source = "".join((r.SOURCE / n).read_text() for n in ("gateway_startup_gate.py", "gateway_path_checks.py"))
    for label in r.ALL_CHECKS:
        assert label.split(" (")[0].split(" (")[0][:40] in source, label
    assert {r.BINDING, r.MEMBERS, r.PROTECTED} <= r.STRANGER_FAILURES and r.STABLE not in r.SYNTHETIC_FAILURES
    # Whole labels for the shared path checks: a reworded one stopped the rehearsal on 25 Dec 2026, and only there.
    import gateway_path_checks as path
    assert {path.LAYOUT, path.BINDING, path.SAFE, path.MEMBERS, path.PROTECTED} <= set(r.ALL_CHECKS)


@pytest.mark.parametrize("after", [[r.VERDICT + " nothing"], ["GATE: PASSED."], ["GATE: something else"], ["trailing output"]])
def test_the_refusal_must_be_the_only_verdict_and_the_last_line(after):
    want = r.SYNTHETIC_FAILURES
    with pytest.raises(AssertionError):
        r.check_gate("\n".join([transcript(want), *after]), 1, want)
    r.check_gate(transcript(want) + "\n\n", 1, want)                                  # blank lines are not output
    with pytest.raises(AssertionError):                                                # a contradiction before it, too
        r.check_gate(transcript(want, extra=["GATE: PASSED."]), 1, want)


def test_cleanup_removes_nothing_once_the_daemon_can_no_longer_be_verified(tmp_path, capsys):
    daemon = r.Daemon()
    daemon.proc = SimpleNamespace(pid=7, poll=lambda: None)
    daemon.verified = True                                                             # verified earlier in the run
    (tmp_path / "docker.pid").write_text("999")
    removed = []
    with mock.patch.object(r, "WORK", tmp_path), mock.patch.object(r, "docker", return_value=str(tmp_path / "docker")), \
            mock.patch.object(r, "sh", lambda *a, **k: removed.append(a)):
        daemon.cleanup(["one", "two"])
        assert removed == [] and daemon.verified is False and "cleanup skipped" in capsys.readouterr().out
        (tmp_path / "docker.pid").write_text("7")
        daemon.cleanup(["one", "two"])
    assert [a[-1] for a in removed] == ["two", "one"]


def test_only_the_named_check_may_go_either_way():
    want, either = r.RESTART_FAILURES, frozenset({r.LAYOUT})
    r.check_gate(transcript(want), 1, want, either=either)
    r.check_gate(transcript(want | {r.LAYOUT}), 1, want, either=either)
    with pytest.raises(AssertionError):
        r.check_gate(transcript(want | {r.PROTECTED}), 1, want, either=either)
    with pytest.raises(AssertionError):
        r.check_gate(transcript(want, drop=(r.LAYOUT,)), 1, want, either=either)      # it must still be reported


def answered(code):
    return mock.patch.object(r, "sh", return_value=SimpleNamespace(returncode=code, stdout="", stderr=""))


@pytest.mark.parametrize("code", [1, 124, 127, -9])
def test_a_broken_probe_is_never_read_as_blocked(code):
    with answered(code):
        for check in (r.require_blocked, r.require_allowed):
            with pytest.raises(AssertionError, match="probe failed"):
                check(5, "10.0.0.1", 4004)


@pytest.mark.parametrize("code", [0, 3])
def test_any_delivered_connection_is_a_leak(code):
    with answered(code), pytest.raises(AssertionError, match="got through"):
        r.require_blocked(5, "10.0.0.1", 4005)


def test_a_block_that_no_rule_of_ours_counted_is_not_evidence():
    with answered(2), mock.patch.object(r, "drop_count", return_value=3):
        with pytest.raises(AssertionError, match="no drop rule"):
            r.require_dropped(5, "10.0.0.1", 4005)
    with answered(2), mock.patch.object(r, "drop_count", side_effect=[3, 4]):
        r.require_dropped(5, "10.0.0.1", 4005)
    with answered(3):
        with pytest.raises(AssertionError):
            r.require_allowed(5, "10.0.0.1", 4004)


def test_the_probe_script_reports_each_outcome():
    """Run the real probe source against local sockets."""
    import socket
    import threading
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    replies = [b"LAB", b"XXX", b""]

    def serve():
        for reply in replies:
            conn, _ = server.accept()
            conn.sendall(reply)
            conn.close()
    threading.Thread(target=serve, daemon=True).start()
    port = str(server.getsockname()[1])
    codes = [subprocess.run([sys.executable, "-I", "-c", r.DIAL, "127.0.0.1", port]).returncode for _ in replies]
    server.close()
    assert codes == [0, 3, 3]
    assert subprocess.run([sys.executable, "-I", "-c", r.DIAL, "127.0.0.1", port]).returncode == 2


def test_flags_are_switched_only_in_the_copy_and_must_match_exactly_once(tmp_path):
    before = r.source_digest()
    with mock.patch.object(r, "WORK", tmp_path), mock.patch.object(r, "TOOLS", tmp_path / "repo" / "deploy" / "contabo"):
        r.prepare_tools()
        for name, flag in r.FLAGS:
            assert f"\n{flag} = True" in (r.TOOLS / name).read_text()
    assert r.source_digest() == before
    with mock.patch.object(r, "TOOLS", tmp_path / "again"), mock.patch.object(r, "WORK", tmp_path), \
            mock.patch.object(r, "FLAGS", (("quarantine_apply.py", "NO_SUCH_FLAG"),)):
        with pytest.raises(AssertionError):
            r.prepare_tools()
