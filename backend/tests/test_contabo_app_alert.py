"""The "OlbosTrade is down" alert: a sign of life is sent only while everything works, and it carries nothing about the account."""
from __future__ import annotations

import os
import pty
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/contabo/app_alert.sh"
URL = "https://hc-ping.com/01234567-89ab-cdef-0123-456789abcdef"
FAKES = {
    "id": "echo 0",
    "timeout": 'shift; exec "$@"',
    "docker": '''case "$*" in
  exec*) [ "${DOWN:-}" != silent ] || exit 7; echo "{\\"broker_connected\\":${BROKER:-true}}" ;;
  *web*) [ "${DOWN:-}" = web ] && echo exited || echo running ;;
  *) [ "${DOWN:-}" = "${@: -1}" ] && echo exited || echo healthy ;;
esac''',
    "curl": 'echo "$* | $(cat)" >> "$LOG"; [ -z "${OFFLINE:-}" ]',
}


@pytest.fixture
def alert(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in FAKES.items():
        (bin_dir / name).write_text("#!/bin/bash\n" + body + "\n")
        (bin_dir / name).chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.defpath}", "LOG": str(tmp_path / "sent"), "OLBOS_ALERT_CONF": str(tmp_path / "conf"), "OLBOS_ALERT_DIR": str(tmp_path / "state"),
           "OLBOS_ALERT_BIN": str(tmp_path / "installed"), "OLBOS_ALERT_CRON": str(tmp_path / "cron")}

    class Alert:
        path = tmp_path

        def configured(self):
            (tmp_path / "conf").mkdir()
            (tmp_path / "conf/alert.conf").write_text(f"BACKEND=app\nFRONTEND=web\nDASHBOARD=dash\nDB=db\nURL={URL}\n")
            return self

        def sent(self):
            return (tmp_path / "sent").read_text().splitlines() if (tmp_path / "sent").exists() else []

        def __call__(self, *args, answer=None, **extra):
            full = {**env, **extra}
            if answer is None:
                return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=full, timeout=30, start_new_session=True)
            pid, fd = pty.fork()
            if pid == 0:
                os.execvpe("bash", ["bash", str(SCRIPT), *args], full)
            os.write(fd, answer.encode() + b"\n")
            seen = ""
            while True:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                seen += data.decode()
            os.close(fd)
            return subprocess.CompletedProcess(args, os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), seen, seen)
    return Alert()


def test_a_working_app_sends_one_bare_signal(alert):
    done = alert.configured()("run")
    assert done.returncode == 0 and "RESULT: up" in done.stdout, done.stderr
    [line] = alert.sent()
    args, address = line.split(" | ")
    assert address == f'url = "{URL}"' and "hc-ping" not in args             # not in the process list
    assert not re.search(r"(^| )(-d|--data\S*|-F|-H)( |$)", args)


@pytest.mark.parametrize("broken,reason", [
    ({"DOWN": "app"}, "the app is not running"), ({"DOWN": "silent"}, "the app does not answer"), ({"BROKER": "false"}, "not connected to IBKR"),
    ({"BROKER": "null"}, "not connected to IBKR"), ({"DOWN": "web"}, "the web page"), ({"DOWN": "dash"}, "the dashboard"),
    ({"DOWN": "db"}, "the database"), ({"DOWN": "coolify-proxy"}, "the web proxy")])
def test_no_signal_is_sent_while_anything_is_down(alert, broken, reason):
    done = alert.configured()("run", **broken)
    assert done.returncode == 1 and reason in done.stdout and not alert.sent()
    status = alert("status", **broken)
    assert status.returncode == 1 and reason in status.stderr


def test_only_changes_are_logged(alert):
    alert.configured()
    for extra in ({}, {}, {"DOWN": "app"}, {"DOWN": "app"}, {}):
        alert("run", **extra)
    log = (alert.path / "state/log.txt").read_text().splitlines()
    assert [l.split("  ", 1)[1] for l in log] == ["up", "the app is not running", "up"]


def test_a_signal_that_was_not_accepted_is_reported(alert):
    done = alert.configured()("run", OFFLINE="1")
    assert done.returncode == 1 and "could not be sent" in done.stderr and "RESULT" not in done.stdout


def test_the_test_asks_for_a_real_alert(alert):
    assert "RESULT: test_sent" in alert.configured()("test").stdout
    assert alert.sent()[0].endswith(f'url = "{URL}/fail"')


def test_setup_installs_a_job_the_server_check_accepts(alert):
    done = alert("setup", "app", "web", "dash", "db", answer=URL)
    assert done.returncode == 0 and "RESULT: alert_installed" in done.stdout, done.stdout
    cron = (alert.path / "cron").read_text()
    assert cron.endswith("\n") and "*/5 * * * * root " in cron
    assert not re.search(r"gateway|ibkr|@reboot", cron, re.I)                # gateway_startup_gate.py refuses a cron file with these
    assert (alert.path / "conf/alert.conf").stat().st_mode & 0o777 == 0o600
    assert "already set up" in alert("setup", "app", "web", "dash", "db", answer=URL).stdout


@pytest.mark.parametrize("url", ["", "https://example.com/x", URL + "/fail", URL + '"; x', "http" + URL[5:]])
def test_setup_refuses_another_address(alert, url):
    done = alert("setup", "app", "web", "dash", "db", answer=url)
    assert done.returncode == 1 and "not a ping URL" in done.stdout and not alert.sent() and not (alert.path / "conf").exists()


def test_it_only_reads():
    code = "\n".join(l for l in SCRIPT.read_text().splitlines() if not l.lstrip().startswith("#"))
    assert not re.search(r"docker (start|stop|restart|run|rm|kill|compose)", code)
