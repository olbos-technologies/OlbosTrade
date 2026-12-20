"""Offline-seeded Gateway settings volume tool (deploy/contabo/gateway_settings_seed.py): driven with a scripted fake docker."""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "contabo"))
import gateway_settings_seed as gss  # noqa: E402
import ibkr_vendor_dns_lab as lab  # noqa: E402

VOL = "olbostrade_gateway_settings_2026"
GOOD_READBACK = f"Peer={lab.SEED_PEER}\nRegion={lab.SEED_REGION}\n"


def cp(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class FakeDocker:
    def __init__(self, volume_exists=False, image=True, create=0, write=0, readback=GOOD_READBACK, read_rc=0, inspect_err="Error: no such volume"):
        self.volume_exists, self.image, self.create, self.write, self.readback, self.read_rc, self.inspect_err = (
            volume_exists, image, create, write, readback, read_rc, inspect_err)
        self.calls = []

    def __call__(self, argv):
        assert gss.allowed(argv, VOL, "Communication") or gss.allowed(argv, VOL, "Logon"), argv
        self.calls.append(argv)
        rest = argv[len(gss.DOCKER):]
        if rest[:2] == ["volume", "inspect"]:
            return cp(0, "[{}]") if self.volume_exists else cp(1, "[]", self.inspect_err)
        if rest[:2] == ["image", "inspect"]:
            return cp(0 if self.image else 1)
        if rest[:2] == ["volume", "create"]:
            return cp(self.create)
        if rest[0] == "run" and lab.SEED_SCRIPT in rest:
            return cp(self.write)
        if rest[0] == "run" and lab.READBACK_SCRIPT in rest:
            return cp(self.read_rc, self.readback)
        raise AssertionError(argv)


def verbs(fake):
    return [" ".join(c[len(gss.DOCKER):][:2]) for c in fake.calls]


def test_the_pinned_image_is_the_one_the_gateway_compose_file_uses():
    compose = (ROOT / "docker-compose.coolify.ibkr-isolated.yml").read_text()
    assert gss.IMAGE in compose
    assert re.fullmatch(r"ghcr\.io/gnzsnz/ib-gateway@sha256:[0-9a-f]{64}", gss.IMAGE)
    assert f"gateway_settings:{lab.JTS_DIR}" in compose                                     # the volume is mounted where the seed is written


def test_a_dry_run_only_inspects_and_changes_nothing():
    fake = FakeDocker()
    status, lines = gss.seed(VOL, runner=fake)
    assert status == "dry_run_ok" and verbs(fake) == ["volume inspect", "image inspect"]
    assert any("--execute --confirm" in line for line in lines)


def test_execute_creates_seeds_and_verifies_a_new_volume_and_starts_nothing():
    fake = FakeDocker()
    status, lines = gss.seed(VOL, execute=True, confirm=VOL, runner=fake)
    assert status == "seeded_verified"
    assert verbs(fake) == ["volume inspect", "image inspect", "volume create", "run --rm", "run --rm"]
    for call in fake.calls[3:]:
        for flag in ("--network", "none", "--cap-drop", "ALL", "no-new-privileges", "--read-only", "--pull", "never", "/bin/sh"):
            assert flag in call
        assert "-e" not in call and "--env" not in call and "--privileged" not in call and "--user" not in call
    joined = " ".join(" ".join(c) for c in fake.calls)
    for banned in ("docker start", " start ", "exec", " rm ", "volume rm", "stop", "kill", "prune", "ibkr-gateway"):
        assert banned not in joined, banned
    assert "nothing was started" in "\n".join(lines)


@pytest.mark.parametrize("fake,kw", [
    (FakeDocker(volume_exists=True), {}), (FakeDocker(inspect_err="permission denied"), {}), (FakeDocker(image=False), {}),
])
def test_an_existing_or_unknown_volume_or_a_missing_image_refuses_before_any_change(fake, kw):
    status, _ = gss.seed(VOL, execute=True, confirm=VOL, runner=fake)
    assert status == "refused" and "volume create" not in verbs(fake) and not any(v.startswith("run") for v in verbs(fake))


def test_a_timed_out_or_missing_inspect_is_not_read_as_absent():
    class Dead:
        def __call__(self, argv):
            return subprocess.CompletedProcess(argv, 124, "", "")
    assert gss.seed(VOL, execute=True, confirm=VOL, runner=Dead())[0] == "refused"


@pytest.mark.parametrize("name", ["", "a", "Has Space", "../x", "x;rm -rf /", "UPPER", "-lead", "v" * 80])
def test_unacceptable_volume_names_and_sections_refuse(name):
    fake = FakeDocker()
    assert gss.seed(name, execute=True, confirm=name, runner=fake)[0] == "refused" and fake.calls == []
    assert gss.seed(VOL, "Other", runner=fake)[0] == "refused" and fake.calls == []


def test_execute_needs_the_exact_confirmation():
    for confirm in ("", "wrong", VOL + "x"):
        fake = FakeDocker()
        status, _ = gss.seed(VOL, execute=True, confirm=confirm, runner=fake)
        assert status == "refused" and "volume create" not in verbs(fake)


def test_failures_after_creation_are_reported_and_nothing_is_removed():
    for fake, status in ((FakeDocker(create=1), "seed_failed"), (FakeDocker(write=1), "seed_failed")):
        assert gss.seed(VOL, execute=True, confirm=VOL, runner=fake)[0] == status
        assert not any(v.startswith("volume rm") or v.startswith("rm") for v in verbs(fake))


@pytest.mark.parametrize("readback", ["", f"Peer={lab.SEED_PEER}\n", GOOD_READBACK + "Peer=ndc1.ibllc.com:4001\n", GOOD_READBACK + "secret=x\n",
                                       "Peer=cdc1.ibllc.com:4001\nRegion=other\n"])
def test_a_readback_that_is_not_exactly_the_two_lines_is_a_mismatch(readback):
    status, lines = gss.seed(VOL, execute=True, confirm=VOL, runner=FakeDocker(readback=readback))
    assert status == "readback_mismatch" and "do not start the Gateway" in "\n".join(lines)
    assert gss.seed(VOL, execute=True, confirm=VOL, runner=FakeDocker(read_rc=1))[0] == "readback_mismatch"


def test_the_seeded_values_are_the_constants_of_the_capture_lab():
    assert gss.EXPECTED_READBACK == sorted([f"Peer={lab.SEED_PEER}", f"Region={lab.SEED_REGION}"])
    assert lab.SEED_PEER == "cdc1.ibllc.com:4001" and lab.SEED_REGION == "usr"


def test_an_unexpected_error_never_leaks_and_the_command_gate_is_exact():
    class Boom:
        def __call__(self, argv):
            raise RuntimeError("secret detail")
    status, lines = gss.seed(VOL, execute=True, confirm=VOL, runner=Boom())
    assert status == "seed_failed" and "secret" not in "\n".join(lines)
    assert not gss.allowed(gss.DOCKER + ["volume", "rm", VOL], VOL, "Communication")
    assert not gss.allowed(gss.DOCKER + ["start", "ibkr-gateway"], VOL, "Communication")
    assert not gss.allowed(gss.DOCKER + ["volume", "inspect", "other"], VOL, "Communication")
    bad = gss._run_argv(VOL, "Communication", False) + ["--privileged"]
    assert not gss.allowed(bad, VOL, "Communication")


def test_main_dry_run_prints_a_result_line(capsys, monkeypatch):
    monkeypatch.setattr(gss, "run", FakeDocker())
    assert gss.main(["--volume", VOL]) == 0
    assert "RESULT: dry_run_ok" in capsys.readouterr().out
    monkeypatch.setattr(gss, "run", FakeDocker(volume_exists=True))
    assert gss.main(["--volume", VOL]) == 1
