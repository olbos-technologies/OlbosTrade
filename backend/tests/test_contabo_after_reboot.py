"""After a server reboot: nothing starts before the private network is blocked, and only an expired date can be approved again.

Real: the script, on a real terminal. Substituted: docker, the reviewed Python tools and the two scripts it hands over to. The whole
sequence with a real Docker daemon and real firewall rules is a separate rehearsal, not run here.
"""
from __future__ import annotations

import json
import os
import pty
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/contabo/after_reboot_start.sh"
DOCKER = '''echo "docker $*" >> "$CALLS"
f() { echo "$BOX/state.$1"; }
last=${@: -1}
case "$1" in
  inspect) [ -e "$(f "$last")" ] || exit 1
           s=$(cat "$(f "$last")"); case "$*" in *Health*) [ "$s" != running ] || s=${HEALTH:-healthy} ;; esac; echo "$s" ;;
  start|restart) echo running > "$(f "$last")" ;;
  stop) echo exited > "$(f "$last")" ;;
  exec) echo '{"broker_connected":true}' ;;
esac'''
TOOL = '''case "$1" in -|-c) exec {python} "$@" ;; esac
name=$(basename "$1"); echo "$name ${{*:2}}" >> "$CALLS"
case "$name $*" in
  gateway_startup_gate*) [ -e "$BOX/draft" ] && ! grep -q expires "$BOX/approval.json" && echo "[FAIL] peers" || echo "AUDIT AUTOMATED CHECKS PASSED" ;;
  management_inventory*) echo ok ;;
  management_approval_draft*--show*) echo "proposal digest=abc" ;;
  management_approval_draft*) cp "$BOX/draft" "${{@: -1}}"; echo "expires 2027-01-12 (14 days)" ;;
  quarantine_apply*status*) [ ! -e "$BOX/blocked" ] || echo "RESULT: verified_present" ;;
  quarantine_apply*--execute*) [ -n "${{NOBLOCK:-}}" ] || touch "$BOX/blocked"; echo "RESULT: installed_verified" ;;
  quarantine_apply*install*) echo "plan digest 0123456789ab"; echo "RESULT: dry_run" ;;
  holder_precheck*) echo "quarantine verified; both pinned networks unchanged and empty" ;;
esac'''
ROWS = [{"id": "a", "name": "coolify", "image_id": "i", "risks": ["r"], "role": "m", "config_sha256": "old"}]
CRON = [{"path": "/etc/cron.d/staticroute", "sha256": "c"}]


@pytest.fixture
def box(tmp_path):
    here, bin_dir = tmp_path / "deploy/contabo", tmp_path / "bin"
    here.mkdir(parents=True), bin_dir.mkdir()
    text = SCRIPT.read_text().replace("/etc/olbos/management-exception.json", str(tmp_path / "approval.json"))
    text = text.replace("/etc/olbos/trading-approval", str(tmp_path / "trading-approval")).replace(" -o root -g root", "")
    (here / "after_reboot_start.sh").write_text(text)
    (here / "backend_replace_begin.sh").write_text('echo "begin $* same=$OLBOS_SAME_BACKEND" >> "$CALLS"; [ -z "${BEGIN_FAILS:-}" ]\n')
    (here / "gateway_restart.sh").write_text('echo "restart $*" >> "$CALLS"\n')
    for name, body in {"docker": DOCKER, "python3": TOOL.format(python=os.sys.executable), "id": "echo 0"}.items():
        (bin_dir / name).write_text("#!/bin/bash\n" + body + "\n")
        (bin_dir / name).chmod(0o755)
    (tmp_path / "approval.json").write_text(json.dumps({"peers": ROWS, "cron_files": CRON}))
    for c in ("p-db-1", "p-backend-1", "p-frontend-1", "ibkr-namespace-holder", "ibkr-gateway"):
        (tmp_path / f"state.{c}").write_text("exited\n")
    (tmp_path / "state.dash").write_text("running\n")
    env = {"PATH": f"{bin_dir}:{os.defpath}", "CALLS": str(tmp_path / "calls"), "BOX": str(tmp_path), "OLBOS_REBOOT_WORK": str(tmp_path / "work"), "OLBOS_POLL": "0"}

    class Box:
        path = tmp_path

        def calls(self):
            p = tmp_path / "calls"
            return p.read_text() if p.exists() else ""

        def renewal(self, **peer):
            """The present approval is refused; this is the one the drafting tool would write."""
            (tmp_path / "draft").write_text(json.dumps({"expires": 9, "peers": [{**ROWS[0], **peer}], "cron_files": CRON}))

        def __call__(self, *answers, **extra):
            pid, fd = pty.fork()
            if pid == 0:
                os.execvpe("bash", ["bash", str(here / "after_reboot_start.sh"), "p", "dash"], {**env, **extra})
            seen, waiting = "", list(answers)
            while True:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                seen += data.decode()
                if seen.endswith("to continue: "):
                    os.write(fd, (waiting.pop(0) if waiting else "").encode() + b"\n")
            os.close(fd)
            return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), seen
    return Box()


def started(calls):
    return re.findall(r"^docker start (\S+)", calls, re.M)


def test_it_blocks_the_network_before_it_starts_anything_and_hands_over_in_order(box):
    code, seen = box("RECOVER")
    calls = box.calls()
    assert code == 0 and "RESULT: olbostrade_running" in seen, seen
    assert started(calls) == ["p-db-1", "p-backend-1", "p-frontend-1", "ibkr-namespace-holder"]        # never the Gateway
    order = [calls.index(x) for x in ("quarantine_apply.py install --execute --confirm 0123456789ab", "holder_precheck.py check", "docker start p-db-1",
                                      "begin p-backend-1 p-db-1 same=yes", "restart p-backend-1 --install-firewall --trading-capable", "docker restart dash")]
    assert order == sorted(order)


def test_nothing_changes_without_the_word_or_while_the_gateway_runs(box):
    (box.path / "trading-approval").write_text("on")
    code, seen = box("no")
    assert code == 1 and "not confirmed" in seen
    (box.path / "state.ibkr-gateway").write_text("running\n")
    code, seen = box("RECOVER")
    assert code == 1 and "nothing was changed" in seen
    assert (box.path / "trading-approval").exists() and not (box.path / "work").exists()
    assert not re.search(r"docker (?!inspect)", box.calls())


def test_trading_is_switched_off_before_anything_starts(box):
    (box.path / "trading-approval").write_text("on")
    code, seen = box("RECOVER", HEALTH="starting")             # the database never becomes healthy
    assert code == 1 and "p-db-1 did not become healthy" in seen
    assert started(box.calls()) == ["p-db-1"] and not (box.path / "trading-approval").exists()


def test_an_unconfirmed_network_block_starts_nothing(box):
    code, seen = box("RECOVER", NOBLOCK="1")
    assert code == 1 and "expected: ^RESULT: verified_present" in seen and not started(box.calls())


def test_an_expired_approval_of_the_same_containers_needs_its_own_word(box):
    box.renewal()
    code, _seen = box("RECOVER", "no")
    assert code == 1 and "expires" not in (box.path / "approval.json").read_text() and not started(box.calls())
    code, seen = box("RECOVER", "APPROVE")
    assert code == 0 and "Only the date ran out" in seen and '"expires"' in (box.path / "approval.json").read_text(), seen


@pytest.mark.parametrize("change", [{"id": "b"}, {"image_id": "j"}, {"risks": ["r", "s"]}, {"config_sha256": "new"}])
def test_any_change_to_a_container_is_never_offered_for_approval(box, change):
    box.renewal(**change)
    code, seen = box("RECOVER", "APPROVE")
    assert code == 1 and "have that reviewed" in seen and "Type APPROVE" not in seen
    assert "expires" not in (box.path / "approval.json").read_text() and not started(box.calls())


def test_leftovers_of_an_earlier_attempt_are_stopped_behind_the_block(box):
    for c in ("p-backend-1", "ibkr-namespace-holder"):
        (box.path / f"state.{c}").write_text("running\n")
    code, seen = box("RECOVER")
    calls = box.calls()
    assert code == 0, seen
    assert calls.index("--execute --confirm") < calls.index("docker stop p-backend-1") < calls.index("holder_precheck.py")


def test_a_failed_handover_stops_before_the_gateway(box):
    code, _seen = box("RECOVER", BEGIN_FAILS="1")
    assert code != 0 and "restart p-backend-1" not in box.calls()


def test_it_cannot_run_unattended_or_turn_trading_on():
    text = SCRIPT.read_text()
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert 'read -r -p "$1" reply </dev/tty' in code and not re.search(r"trading_switch|--yes|docker (run|rm|create)|docker compose|quarantine_apply.py release", code)
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
