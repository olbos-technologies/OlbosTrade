"""Read-only seeded-settings checker (deploy/contabo/gateway_settings_check.py), driven with a scripted fake docker."""
from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import gateway_settings_check as gsc  # noqa: E402
import gateway_settings_seed as gss  # noqa: E402

VOL = "olbostrade_gateway_settings_2026"
GOOD = "[Communication] Peer=cdc1.ibllc.com:4001\n[Communication] Region=usr\n"


def cp(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class Fake:
    def __init__(self, info=(0, "local null"), image=0, read=(0, GOOD)):
        self.info, self.image, self.read, self.calls = info, image, read, []

    def __call__(self, argv):
        assert gsc.allowed(argv, VOL), argv
        self.calls.append(argv)
        rest = argv[len(gsc.DOCKER):]
        if rest[:2] == ["volume", "inspect"]:
            return cp(self.info[0], self.info[1])
        if rest[:2] == ["image", "inspect"]:
            return cp(self.image)
        return cp(self.read[0], self.read[1])


def test_an_exactly_seeded_volume_verifies_and_only_reads():
    fake = Fake()
    status, lines = gsc.check(VOL, runner=fake)
    assert status == "verified" and "not an approval to start" in "\n".join(lines)
    run_call = fake.calls[-1]
    assert f"{VOL}:{gsc.JTS_DIR}:ro" in run_call                       # the volume is mounted read-only
    for flag in ("--network", "none", "--cap-drop", "ALL", "no-new-privileges", "--read-only", "--pull", "never", "/bin/sh"):
        assert flag in run_call
    joined = " ".join(" ".join(c) for c in fake.calls)
    for banned in ("volume create", "volume rm", " start ", "exec", "--privileged", " -e ", "--user", ">>"):
        assert banned not in joined, banned
    assert [" ".join(c[len(gsc.DOCKER):][:2]) for c in fake.calls] == ["volume inspect", "image inspect", "run --rm"]


@pytest.mark.parametrize("text", [
    "", "[Communication] Peer=cdc1.ibllc.com:4001\n", "[Communication] Region=usr\n",
    GOOD + "[Communication] Peer=cdc1.ibllc.com:4001\n",                              # duplicate
    GOOD + "[Logon] Peer=ndc1.ibllc.com:4001\n",                                      # another Peer elsewhere is not ignored
    GOOD + "[Logon] Region=eu\n",
    "[Logon] Peer=cdc1.ibllc.com:4001\n[Logon] Region=usr\n",                          # right values, wrong section
    "[Communication] Peer=ndc1.ibllc.com:4001\n[Communication] Region=usr\n",           # wrong server
    "[Communication] Peer=cdc1.ibllc.com:4001\n[Communication] Region=eu\n",
    "[Communication] Peer=cdc1.ibllc.com:4002\n[Communication] Region=usr\n",
    " Peer=cdc1.ibllc.com:4001\n Region=usr\n",                                          # no section header
])
def test_anything_but_exactly_the_two_seeded_lines_is_a_mismatch(text):
    status, lines = gsc.check(VOL, runner=Fake(read=(0, text)))
    assert status == "mismatch" and "do not start the Gateway" in "\n".join(lines)


def test_the_section_is_part_of_the_check():
    other = "[Logon] Peer=cdc1.ibllc.com:4001\n[Logon] Region=usr\n"
    assert gsc.check(VOL, "Logon", runner=Fake(read=(0, other)))[0] == "verified"
    assert gsc.check(VOL, "Communication", runner=Fake(read=(0, other)))[0] == "mismatch"


@pytest.mark.parametrize("info", ["local {\"device\":\"/etc\",\"o\":\"bind\",\"type\":\"none\"}", "nfs null", "local {}", "", "local null extra"])
def test_a_volume_that_is_not_a_plain_local_volume_is_not_acceptable(info):
    fake = Fake(info=(0, info))
    assert gsc.check(VOL, runner=fake)[0] == "volume_not_acceptable" and not any(c[len(gsc.DOCKER)] == "run" for c in fake.calls)


def test_a_missing_volume_a_missing_image_or_a_failed_read_never_verifies():
    assert gsc.check(VOL, runner=Fake(info=(1, "")))[0] == "unreadable"
    fake = Fake(image=1)
    assert gsc.check(VOL, runner=fake)[0] == "refused" and not any(c[len(gsc.DOCKER)] == "run" for c in fake.calls)
    assert gsc.check(VOL, runner=Fake(read=(1, GOOD)))[0] == "unreadable"

    class Dead:
        def __call__(self, argv):
            return subprocess.CompletedProcess(argv, 124, "", "")
    assert gsc.check(VOL, runner=Dead())[0] == "unreadable"


@pytest.mark.parametrize("name", ["", "a", "Has Space", "../x", "x;rm -rf /", "UPPER", "-lead", "v" * 80])
def test_unacceptable_names_and_sections_refuse_without_running_anything(name):
    fake = Fake()
    assert gsc.check(name, runner=fake)[0] == "refused" and fake.calls == []
    assert gsc.check(VOL, "Other", runner=fake)[0] == "refused" and fake.calls == []


def test_the_command_gate_is_exact_and_errors_do_not_leak():
    ok = gsc._read_argv(VOL)
    assert gsc.allowed(ok, VOL) and not gsc.allowed(ok + ["--privileged"], VOL)
    assert not gsc.allowed([a.replace(":ro", "") for a in ok], VOL)                     # a writable mount is never allowed
    assert not gsc.allowed(gsc.DOCKER + ["volume", "inspect", "--format", gsc.INSPECT_FORMAT, "other"], VOL)
    assert not gsc.allowed(gsc.DOCKER + ["volume", "rm", VOL], VOL)

    class Boom:
        def __call__(self, argv):
            raise RuntimeError("secret detail")
    status, lines = gsc.check(VOL, runner=Boom())
    assert status == "unreadable" and "secret" not in "\n".join(lines)


def test_the_script_strips_carriage_returns_and_prints_only_peer_and_region_with_their_section():
    import shutil
    if shutil.which("awk") is None or shutil.which("tr") is None:
        pytest.skip("awk/tr unavailable")
    import tempfile
    with tempfile.NamedTemporaryFile("wb", suffix=".ini") as f:
        f.write(b"[Logon]\r\nsecret=x\r\n[Communication]\r\nPeer=cdc1.ibllc.com:4001\r\nRegion=usr\r\nToken=abc\r\n")
        f.flush()
        out = subprocess.run(["/bin/sh", "-c", gsc.SCRIPT, "sh", f.name], capture_output=True, text=True).stdout
    assert sorted(out.splitlines()) == gsc.expected_lines("Communication")
    assert "secret" not in out and "Token" not in out
    missing = subprocess.run(["/bin/sh", "-c", gsc.SCRIPT, "sh", "/nonexistent/x.ini"], capture_output=True, text=True)
    assert missing.stdout == "" and missing.returncode == 0


def test_it_shares_the_seed_tools_pinned_image_and_values_and_main_reports(capsys, monkeypatch):
    assert gsc.IMAGE == gss.IMAGE and gsc.expected_lines("Communication") == sorted(f"[Communication] {x}" for x in gss.EXPECTED_READBACK)
    monkeypatch.setattr(gsc, "run", Fake())
    assert gsc.main(["--volume", VOL]) == 0 and "RESULT: verified" in capsys.readouterr().out
    monkeypatch.setattr(gsc, "run", Fake(read=(0, "")))
    assert gsc.main(["--volume", VOL]) == 1
