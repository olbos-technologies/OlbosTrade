"""deploy/hetzner/replace_ibkr_gateway.sh — what it does, and what it refuses.

Background. On 2026-12-18 IBKR retired Gateway 10.45.1g and the hand-started
container could not log in. The replacement was done by hand and two traps cost
three attempts: the OLD settings volume hid the new install, and copying the
old container's IB_GATEWAY_VERSION would have pinned the old version. The script
exists so neither is repeated, and so credentials never reach a terminal.

Real: the script, executed by bash. Substituted: `docker`, a stub on PATH that
answers `inspect` from a scripted container and records every other call (and
copies the --env-file it was given, so the test can read what would have been
passed). This proves the script's decisions, not that Docker behaves.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "deploy" / "hetzner" / "replace_ibkr_gateway.sh"
DIGEST = "sha256:" + "ab" * 32
IMAGE = f"ghcr.io/gnzsnz/ib-gateway@{DIGEST}"
SECRET = "hunter2-do-not-print"

# The container's env as `docker inspect` shows it: operator settings mixed with
# image-owned values. Credentials are fake and deliberately recognisable.
CONTAINER_ENV = "\n".join([
    "TRADING_MODE=paper", "GATEWAY_OR_TWS=gateway", "READ_ONLY_API=no",
    "TWOFA_TIMEOUT_ACTION=restart", "EXISTING_SESSION_DETECTED_ACTION=primaryoverride",
    "TWS_USERID=paperuser123", f"TWS_PASSWORD={SECRET}",
    "IB_GATEWAY_VERSION=10.45.1g", "TWS_MAJOR_VRSN=10.45.1g",
    "TWS_PATH=/home/ibgateway/Jts", "HOME=/home/ibgateway", "PATH=/usr/bin",
])

_STUB = r"""#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$1" in
  inspect)
    case "$*" in
      *"range .Mounts"*) printf '%s' "${STUB_VOLUME-ibkr-gateway_ibkr_settings}" ;;
      *"range .Config.Env"*) printf '%s\n' "$STUB_ENV" ;;
      *) : ;;
    esac
    [ "${STUB_MISSING:-0}" = 1 ] && exit 1
    ;;
  run)
    prev=""
    for a in "$@"; do
      [ "$prev" = "--env-file" ] && cp "$a" "$STUB_ENVCOPY"
      prev="$a"
    done
    ;;
  cp) mkdir -p "$3" ;;
esac
exit 0
"""


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "docker").write_text(_STUB); (bindir / "docker").chmod(0o755)
    log = tmp_path / "docker.log"; log.write_text("")
    work = tmp_path / "work"; work.mkdir()

    class E: ...
    e = E()
    e.log, e.work, e.envcopy = log, work, tmp_path / "envcopy"
    e.base = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "STUB_LOG": str(log),
              "STUB_ENV": CONTAINER_ENV, "STUB_ENVCOPY": str(e.envcopy),
              "BACKUP_ROOT": str(work), "ENV_DIR": str(work), "STAMP": "20261218"}

    def run(*args, **extra):
        return subprocess.run(["bash", str(SCRIPT), *args], env={**e.base, **extra},
                              capture_output=True, text=True, timeout=60)
    e.run = run
    e.calls = lambda: [l for l in log.read_text().splitlines() if l.startswith("docker ")]
    e.verbs = lambda: [c.split()[1] for c in e.calls()]
    return e


GOOD = ("--image", IMAGE, "--volume", "ibkr-gateway_ibkr_settings_1050")


def test_the_script_exists_and_is_executable():
    assert SCRIPT.exists() and os.access(SCRIPT, os.X_OK)


def test_a_dry_run_changes_nothing_and_says_so(env):
    r = env.run(*GOOD)
    assert r.returncode == 0 and "DRY RUN" in r.stdout
    assert not {"stop", "rename", "run", "cp", "pull", "rm"} & set(env.verbs())
    assert "rm -f ibkr-gateway && docker rename ibkr-gateway-prev-20261218" in r.stdout  # rollback is shown


def test_apply_replaces_in_the_safe_order(env):
    r = env.run(*GOOD, "--apply")
    assert r.returncode == 0, r.stderr
    verbs = [v for v in env.verbs() if v in {"pull", "cp", "stop", "rename", "run"}]
    assert verbs == ["pull", "cp", "stop", "rename", "run"]      # backup before the old one is touched
    run_call = next(c for c in env.calls() if c.startswith("docker run"))
    assert IMAGE in run_call and "-v ibkr-gateway_ibkr_settings_1050:/home/ibgateway/Jts" in run_call
    assert "-p 127.0.0.1:4002:4004" in run_call and "--restart unless-stopped" in run_call
    assert any("rename ibkr-gateway ibkr-gateway-prev-20261218" in c for c in env.calls())  # kept, not removed
    assert (env.work / "jts-backup-20261218").is_dir()


def test_the_new_container_does_not_inherit_the_old_version(env):
    """The trap: copying IB_GATEWAY_VERSION would pin the retired 10.45 install."""
    env.run(*GOOD, "--apply")
    names = {l.split("=", 1)[0] for l in env.envcopy.read_text().splitlines() if l}
    assert names == {"TRADING_MODE", "GATEWAY_OR_TWS", "READ_ONLY_API", "TWOFA_TIMEOUT_ACTION",
                     "EXISTING_SESSION_DETECTED_ACTION", "TWS_USERID", "TWS_PASSWORD"}
    assert "IB_GATEWAY_VERSION" not in names and "TWS_MAJOR_VRSN" not in names


@pytest.mark.parametrize("args", [GOOD, (*GOOD, "--apply")])
def test_credentials_are_never_printed(env, args):
    r = env.run(*args)
    assert SECRET not in r.stdout + r.stderr and "paperuser123" not in r.stdout + r.stderr
    assert SECRET not in env.log.read_text()      # nor passed on a command line


def test_the_temporary_settings_file_is_removed_even_on_success(env):
    env.run(*GOOD, "--apply")
    assert list(env.work.glob("gw-env.*")) == []


def test_the_temporary_settings_file_is_owner_only(env):
    # Capture its mode at the moment `docker run` is handed it.
    stub = pathlib.Path(env.base["PATH"].split(":")[0]) / "docker"
    stub.write_text(_STUB.replace('cp "$a" "$STUB_ENVCOPY"', '{ cp "$a" "$STUB_ENVCOPY"; stat -c %a "$a" > "$STUB_ENVCOPY.mode"; }'))
    env.run(*GOOD, "--apply")
    assert pathlib.Path(str(env.envcopy) + ".mode").read_text().strip() == "600"


# ── refusals: each must stop before anything is changed ─────────────────────

@pytest.mark.parametrize("label,args,extra,needle", [
    ("a moving tag", ("--image", "ghcr.io/gnzsnz/ib-gateway:stable", "--volume", "v2"), {}, "--image must be"),
    ("another repository", ("--image", f"ghcr.io/evil/ib-gateway@{DIGEST}", "--volume", "v2"), {}, "--image must be"),
    ("a short digest", ("--image", "ghcr.io/gnzsnz/ib-gateway@sha256:abc", "--volume", "v2"), {}, "--image must be"),
    ("no volume", ("--image", IMAGE), {}, "--volume"),
    ("a bad volume name", ("--image", IMAGE, "--volume", "../etc"), {}, "--volume"),
    ("reusing the volume in use", ("--image", IMAGE, "--volume", "ibkr-gateway_ibkr_settings"), {}, "already in use"),
    ("no such container", GOOD, {"STUB_MISSING": "1"}, "not found"),
    ("live trading mode", GOOD, {"STUB_ENV": CONTAINER_ENV.replace("TRADING_MODE=paper", "TRADING_MODE=live")}, "paper-only"),
    ("a missing password", GOOD, {"STUB_ENV": CONTAINER_ENV.replace(f"TWS_PASSWORD={SECRET}", "TWS_PASSWORD=")}, "TWS_PASSWORD"),
    ("a missing username", GOOD, {"STUB_ENV": CONTAINER_ENV.replace("TWS_USERID=paperuser123\n", "")}, "TWS_USERID"),
])
def test_refusals_happen_before_any_change(env, label, args, extra, needle):
    r = env.run(*args, "--apply", **extra)
    assert r.returncode != 0, label
    assert needle in r.stderr, (label, r.stderr)
    assert not {"stop", "rename", "run", "cp", "pull", "rm"} & set(env.verbs()), label
    assert list(env.work.glob("gw-env.*")) == [], label


def test_an_unknown_argument_is_refused(env):
    assert env.run(*GOOD, "--force").returncode == 2


def test_the_documented_pin_in_the_contabo_candidate_is_not_the_retired_version():
    """The candidate pinned the 10.45 digest IBKR retired; it must never come back."""
    for path in ("docker-compose.coolify.ibkr.yml", "deploy/contabo/IBKR_HANDOVER.md",
                 "backend/tests/test_contabo_ibkr_contract.py"):
        assert "827d7a5b" not in (REPO / path).read_text(), path


def test_a_manual_start_host_is_refused_before_anything_changes(env, tmp_path):
    """The script creates the container with --restart unless-stopped; never on Contabo."""
    marker = tmp_path / "gateway-manual-start"
    marker.write_text("")
    r = env.run(*GOOD, "--apply", OLBOS_GATEWAY_MANUAL_START_MARKER=str(marker))
    assert r.returncode != 0 and "manual-start host" in r.stderr
    assert env.verbs() == []                   # not even an inspect
