"""The rehearsal harness's safety guards. The rehearsal itself runs only on a disposable machine (CI)."""
import os
import pathlib
import sys
from unittest import mock

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import rehearsal_harness as r  # noqa: E402


def guarded(*, euid=0, private=True, env=None, links='[{"ifname":"lo"}]', state=()):
    links_result = mock.Mock(stdout=links)
    with mock.patch.object(r.os, "geteuid", return_value=euid), \
            mock.patch.object(r.os, "readlink", side_effect=lambda p: p if private else "same"), \
            mock.patch.dict(r.os.environ, env or {}, clear=True), \
            mock.patch.object(r, "sh", return_value=links_result), \
            mock.patch.object(r, "HOST_STATE", state):
        r.require_disposable()


def test_it_refuses_anywhere_but_a_blank_disposable_isolated_machine(tmp_path):
    ok = {"OLBOS_REHEARSAL_DISPOSABLE": "1"}
    guarded(env=ok)
    guarded(env={"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"})
    for kwargs in (dict(env=ok, euid=1000), dict(env=ok, private=False), dict(env={}),
                   dict(env={"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}),
                   dict(env=ok, links='[{"ifname":"lo"},{"ifname":"eth0"}]')):
        with pytest.raises(RuntimeError):
            guarded(**kwargs)
    (tmp_path / "gateway-manual-start").write_text("")        # a configured host
    with pytest.raises(RuntimeError, match="already has Olbos state"):
        guarded(env=ok, state=(tmp_path,))


def test_flags_are_switched_only_in_the_copy_and_must_match_exactly_once(tmp_path):
    before = {name: (r.SOURCE / name).read_text() for name, _ in r.FLAGS}
    with mock.patch.object(r, "WORK", tmp_path), mock.patch.object(r, "TOOLS", tmp_path / "repo" / "deploy" / "contabo"):
        r.prepare_tools()
        for name, flag in r.FLAGS:
            assert f"\n{flag} = True" in (r.TOOLS / name).read_text()
    for name, flag in r.FLAGS:
        assert (r.SOURCE / name).read_text() == before[name] and f"\n{flag} = False" in before[name]
    with mock.patch.object(r, "TOOLS", tmp_path / "again"), mock.patch.object(r, "WORK", tmp_path), \
            mock.patch.object(r, "FLAGS", (("quarantine_apply.py", "NO_SUCH_FLAG"),)):
        with pytest.raises(AssertionError):
            r.prepare_tools()


def test_unexpected_gate_failures_are_not_hidden():
    lines = "\n".join(f"[FAIL] {label}" for label in r.SYNTHETIC_FAILURES)
    lines = lines.replace("startup-bypass audit passes", "startup-bypass audit passes (4 failing)")
    assert r.failed_checks(lines) == r.SYNTHETIC_FAILURES
    assert r.failed_checks(lines + "\n[FAIL] dedicated networks hold exactly the planned endpoints") != r.SYNTHETIC_FAILURES
    assert os.path.basename(r.__file__) == "rehearsal_harness.py"
