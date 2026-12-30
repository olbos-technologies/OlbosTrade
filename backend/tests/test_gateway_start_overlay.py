"""docker-compose.coolify.ibkr-start.yml: the only difference from the locked command is the approved vendor start."""
from __future__ import annotations

import os
import pathlib
import re
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = (ROOT / "docker-compose.coolify.ibkr-isolated.yml").read_text()
OVERLAY = (ROOT / "docker-compose.coolify.ibkr-start.yml").read_text()
VENDOR = "/home/ibgateway/scripts/run.sh"
LOCK = '''# Verified vendor Cmd: /home/ibgateway/scripts/run.sh
# Intentionally NO invocation, even with valid settings and approval.
echo "OPS-4.1 preflight passed; unconditional startup lock remains" >&2
exit 1
'''
READ_ONLY = '[ "$$READ_ONLY_API" = yes ] || fail read-only\n'
READ_ONLY_OR_CHOSEN = ('[ "$$READ_ONLY_API:$$OPS4_TRADING_CAPABLE" = yes:no ] || [ "$$READ_ONLY_API:$$OPS4_TRADING_CAPABLE" = no:yes ] '
                       '|| fail read-only\n')
START = '''[ "$$OPS4_START_UNLOCKED" = yes ] || fail start-not-approved
# Verified vendor Cmd of the pinned image.
exec /home/ibgateway/scripts/run.sh
'''


def script(text):
    block = text.split("    command:\n      - |\n", 1)[1].split("    secrets:\n", 1)[0]
    return "".join(line[8:] + "\n" for line in block.splitlines())


def test_only_the_lock_is_replaced_and_the_locked_files_stay_locked():
    base = script(BASE)
    assert base.count(LOCK) == base.count(READ_ONLY) == 1
    assert script(OVERLAY) == base.replace(LOCK, START).replace(READ_ONLY, READ_ONLY_OR_CHOSEN)
    assert 'READ_ONLY_API: "${OPS4_READ_ONLY_API:-yes}"' in OVERLAY and 'OPS4_TRADING_CAPABLE: "${OPS4_TRADING_CAPABLE:-no}"' in OVERLAY
    for name in ("docker-compose.coolify.ibkr.yml", "docker-compose.coolify.ibkr-isolated.yml"):
        assert "exec " + VENDOR not in (ROOT / name).read_text()
    assert 'OPS4_START_UNLOCKED: "${OPS4_START_UNLOCKED:-no}"' in OVERLAY


def test_no_script_or_unit_uses_the_overlay_by_itself():
    users = [p for p in (ROOT / "deploy").rglob("*") if p.suffix in (".sh", ".py", ".service", ".yml")
             and "ibkr-start.yml" in p.read_text(errors="ignore")]
    reader = ROOT / "deploy/contabo/gateway_start.py"
    restart = ROOT / "deploy/contabo/gateway_restart.sh"   # attended only: see the next test
    assert sorted(users) == sorted([reader, restart])  # the reader only compares a container's command with the file
    assert [l for l in reader.read_text().splitlines() if "REVIEWED_OVERLAY." in l] == [
        '    _, marker, block = REVIEWED_OVERLAY.read_text().partition("    command:\\n      - |\\n")']


def test_the_restart_script_is_attended_and_only_ever_creates():
    """The one script that uses the overlay needs two typed words from a terminal, and leaves the start to gateway_start.py."""
    path = ROOT / "deploy/contabo/gateway_restart.sh"
    text = path.read_text()
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert 'read -r -p "$1" reply </dev/tty' in code and "|| stop \"not confirmed\"" in code
    first, removal, create = (code.index(x) for x in ("to continue: \" RESTART", "docker rm", "create --no-recreate"))
    approve, publish, start = (code.index(x) for x in ("to continue: \" START", '--execute --confirm "$DRAFT"', '--execute --confirm "${GID:0:12}"'))
    assert first < removal < create < approve < publish < start
    off, orders = code.index("mv /etc/olbos/trading-approval"), code.index('to continue: " ORDERS')
    assert first < off < orders < code.index("/dev/null /etc/olbos/gateway-trading-capable") < removal
    assert "trading_switch.py" not in code and code.count("/etc/olbos/trading-approval") == 2     # it can only take the approval away
    assert not re.search(r"docker (start|restart|run|exec)|compose [^\n]* (up|start|restart)( |$)|OLBOS_YES|--force|--yes", code)
    assert code.count("docker compose") == 1 and code.count("docker rm") == 1 and code.count("docker volume rm") == 1
    users = [p for p in (ROOT / "deploy").rglob("*") if p.is_file() and p.suffix in (".sh", ".py", ".service", ".timer", ".yml")
             and "gateway_restart.sh" in p.read_text(errors="ignore") and p != path]
    # No unit or cron job may call it. The replacement script only prints the command; the reboot script hands over to it, attended.
    recovery = ROOT / "deploy/contabo/after_reboot_start.sh"
    assert sorted(users) == [recovery, ROOT / "deploy/contabo/backend_replace_begin.sh"]
    assert all(l.startswith(("#", "echo ")) for l in users[0 if users[0] != recovery else 1].read_text().splitlines() if "gateway_restart.sh" in l)
    assert not [p for p in (ROOT / "deploy").rglob("*") if p.is_file() and p != recovery and p.suffix in (".sh", ".py", ".service", ".timer", ".yml")
                and "after_reboot_start.sh" in "\n".join(l.split("#")[0] for l in p.read_text(errors="ignore").splitlines())]
    done = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_replacement_script_backs_up_first_blocks_before_removing_and_never_touches_the_backend():
    text = (ROOT / "deploy/contabo/backend_replace_begin.sh").read_text()
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    order = [code.index(x) for x in ("trading is on; turn trading off first", "to continue: \" REPLACE", "pg_dump", "pg_restore --list", 'docker stop "$GATEWAY"',
                                     "RESULT: verified_present' python3", "ibkr_compatibility_retire.py --execute", "RESULT: ready_for_redeploy")]
    assert order == sorted(order)
    assert not re.search(r"docker (start|restart|rm|run|kill|volume)|docker compose|pg_restore (?!--list)|psql|quarantine_apply.py release|--yes", code)
    assert code.count("docker stop") == 1


def test_the_firewall_option_needs_its_own_word_and_is_exclusive_with_an_installed_firewall():
    code = (ROOT / "deploy/contabo/gateway_restart.sh").read_text()
    recorded, asked, applied, policy, released = (code.index(x) for x in (
        "a firewall installation is still recorded", "to continue: \" INSTALL", '--execute --confirm "$SEALED"', "> /etc/olbos/gateway-policy.fingerprint", '--execute --confirm "$STATE"'))
    assert recorded < code.index("docker rm") < asked < applied < policy < released
    assert "set -C; printf" in code                           # the policy file is never overwritten


def test_the_restart_script_refuses_without_a_terminal(tmp_path):
    """No terminal (cron, a unit, a pipe): it stops at the first question, before it changes anything."""
    calls, bin_dir = tmp_path / "calls", tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(f'#!/bin/sh\necho "$*" >> {calls}\ncase "$*" in *ibkr-gateway) echo exited ;; *) echo running ;; esac\n')
    (bin_dir / "id").write_text("#!/bin/sh\necho 0\n")
    for name in ("docker", "id"):
        (bin_dir / name).chmod(0o755)
    script_copy = tmp_path / "deploy/contabo/gateway_restart.sh"
    script_copy.parent.mkdir(parents=True)
    secret = tmp_path / "secret"
    secret.write_text("synthetic")
    script_copy.write_text((ROOT / "deploy/contabo/gateway_restart.sh").read_text().replace("/etc/olbos/secrets/ibkr_password", str(secret)))
    script_copy.write_text(script_copy.read_text().replace("/var/lib/olbos/compatibility-journal.bundle.json", str(secret)))
    done = subprocess.run(["bash", str(script_copy), "backend-1"], input="RESTART\nSTART\n", capture_output=True, text=True, timeout=10,
                          start_new_session=True, env={"PATH": f"{bin_dir}:{os.defpath}", "OLBOS_WORK": str(tmp_path / "work")})
    assert done.returncode == 1 and "not confirmed" in done.stderr
    assert not (tmp_path / "work").exists()
    assert all(line.startswith("inspect ") for line in calls.read_text().splitlines())


@pytest.mark.parametrize("unlocked,password_ok,api,capable,code,said", [
    ("no", True, "yes", "no", 1, "start-not-approved"), ("yes", False, "yes", "no", 1, "password-file"), ("yes", True, "yes", "no", 0, "VENDOR STARTED"),
    ("yes", True, "no", "yes", 0, "VENDOR STARTED"), ("yes", True, "no", "no", 1, "read-only"), ("yes", True, "yes", "yes", 1, "read-only"),
    ("yes", True, "", "yes", 1, "read-only")])
def test_the_command_reaches_the_vendor_only_when_approved_and_every_check_passes(tmp_path, unlocked, password_ok, api, capable, code, said):
    password, vendor = tmp_path / "password", tmp_path / "run.sh"
    if password_ok:
        password.write_text("synthetic")
        password.chmod(0o400)
    vendor.write_text("#!/bin/sh\necho VENDOR STARTED\n")
    vendor.chmod(0o700)
    body = script(OVERLAY).replace("$$", "$").replace("/run/secrets/ibkr_password", str(password)).replace("exec " + VENDOR, f"exec {vendor}")
    env = dict(PATH=os.defpath, OPS4_HANDOVER_APPROVED="yes", OPS4_START_UNLOCKED=unlocked, TRADING_MODE="paper", DUAL_MODE="no",
               GATEWAY_OR_TWS="gateway", CUSTOM_CONFIG="no", READ_ONLY_API=api, OPS4_TRADING_CAPABLE=capable, EXISTING_SESSION_DETECTED_ACTION="secondary",
               TWOFA_TIMEOUT_ACTION="exit", RELOGIN_AFTER_TWOFA_TIMEOUT="no", ALLOW_BLIND_TRADING="no", VNC_SERVER_PASSWORD="",
               TWS_USERID="dummy", TWS_PASSWORD="", TWS_PASSWORD_FILE=str(password))
    done = subprocess.run(["/bin/sh", "-ec", body], env=env, capture_output=True, text=True, timeout=5)
    assert done.returncode == code and said in done.stdout + done.stderr and "synthetic" not in done.stdout + done.stderr
