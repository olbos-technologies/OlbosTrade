"""The daily database backup on Contabo: a run counts only when the encrypted off-server copy was read back and matched."""
from __future__ import annotations

import os
import pty
import re
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/contabo/db_backup.sh"
FAKES = {
    "id": "echo 0",
    "docker": '''echo "docker $*" >> "$LOG"
case "$*" in
  *pg_dump*) [ "${FAIL:-}" != dump ] || { echo partial; exit 1; }; echo "DUMP of production" ;;
  *"pg_restore --list"*) cat >/dev/null; [ "${FAIL:-}" = empty ] || echo "1; TABLE DATA public trades" ;;
  *"pg_restore -U"*) [ "${FAIL:-}" != restore ] || exit 1; cat > "$LOG.restored" ;;
  *State.Status*) echo "${DB_STATE:-running}" ;;
  *Config.Image*) echo postgres:test ;;
  *information_schema*) echo 64 ;;
  *"count(*) from trades"*) echo 120 ;;
esac''',
    # `remote` calls look like: rclone --config F --contimeout 30s --timeout 5m --retries 3 <verb> ...
    "rclone": '''shift 8; echo "rclone $*" >> "$LOG"; verb=$1; shift
case "$verb" in
  copyto) [ "${FAIL:-}" != upload ] || exit 1
          src=${1#offsite:bucket-1/}; dst=${2#offsite:bucket-1/}
          case "$1" in offsite:*) cp "$REMOTE/$src" "$2" ;; *) cp "$1" "$REMOTE/$dst" ;; esac ;;
  cat) [ "${FAIL:-}" != corrupt ] || { echo other; exit 0; }; cat "$REMOTE/${1#offsite:bucket-1/}"; [ "${FAIL:-}" != readback ] || exit 1 ;;
  lsf) [ "${FAIL:-}" != login ] || exit 1; ls "$REMOTE" ;;
esac''',
    "age": '''if [ "$1" = -r ]; then [ "${FAIL:-}" != encrypt ] || exit 1; { echo "for $2"; cat "$5"; } > "$4"
else [ "$(cat "$3")" = AGE-SECRET-KEY-1GOOD ] || exit 1; tail -n +2 "$6" > "$5"; fi''',
    "age-keygen": '''if [ "${1:-}" = -y ]; then [ "$(cat "$2")" = AGE-SECRET-KEY-1GOOD ] && echo age1good; else echo AGE-SECRET-KEY-1GOOD; fi''',
}


@pytest.fixture
def box(tmp_path):
    bin_dir, remote = tmp_path / "bin", tmp_path / "remote"
    bin_dir.mkdir(), remote.mkdir()
    for name, body in FAKES.items():
        (bin_dir / name).write_text("#!/bin/bash\n" + body + "\n")
        (bin_dir / name).chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.defpath}", "LOG": str(tmp_path / "calls"), "REMOTE": str(remote), "OLBOS_BACKUP_CONF": str(tmp_path / "conf"),
           "OLBOS_BACKUP_DIR": str(tmp_path / "local"), "OLBOS_BACKUP_BIN": str(tmp_path / "installed"), "OLBOS_BACKUP_CRON": str(tmp_path / "cron")}

    class Box:
        path, local, conf = tmp_path, tmp_path / "local", tmp_path / "conf"
        offsite = remote

        def configured(self):
            self.conf.mkdir()
            (self.conf / "backup.conf").write_text("DB_CONTAINER=db-1\nBUCKET=bucket-1\nRECIPIENT=age1good\n")
            return self

        def __call__(self, *args, answers=None, **extra):
            """Run it. With `answers` it gets a real terminal, and everything the terminal showed is returned as `seen`."""
            full = {**env, **{k: str(v) for k, v in extra.items()}}
            if answers is None:
                return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=full, timeout=60, start_new_session=True)
            pid, fd = pty.fork()
            if pid == 0:
                os.execvpe("bash", ["bash", str(SCRIPT), *args], full)
            seen, waiting = "", list(answers)
            while True:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                seen += data.decode()
                if waiting and seen.rstrip(" ").endswith(":") and not seen.endswith("\n"):
                    os.write(fd, waiting.pop(0).encode() + b"\n")
                    seen += "<answered>"
            code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
            os.close(fd)
            return subprocess.CompletedProcess(args, code, seen, seen)

        def dumps(self):
            return sorted(p.name for p in self.local.glob("olbostrade-*.dump"))

        def old_copy(self):
            self.local.mkdir(exist_ok=True)
            old = self.local / "olbostrade-20200101T000000Z.dump"
            old.write_text("old")
            os.utime(old, (time.time() - 40 * 86400,) * 2)
            return old
    return Box()


def test_a_complete_run_keeps_a_local_copy_and_a_verified_encrypted_one(box):
    old = box.configured().old_copy()
    left = box.local / ".work.power-cut"
    left.mkdir()
    os.utime(left, (time.time() - 3 * 86400,) * 2)
    done = box("run")
    assert done.returncode == 0 and "RESULT: backup_complete" in done.stdout, done.stderr
    [name] = box.dumps()
    assert not old.exists() and (box.local / name).stat().st_mode & 0o777 == 0o600
    [copy] = box.offsite.iterdir()
    assert copy.name == name + ".age" and copy.read_text().startswith("for age1good\n")       # encrypted for the owner's key
    assert "RESULT: backup_recent" in box("status").stdout
    assert not [p for p in box.local.iterdir() if p.name.startswith(".work")]


@pytest.mark.parametrize("fail,local_copy", [("dump", False), ("empty", False), ("encrypt", True), ("upload", True), ("corrupt", True),
                                             ("readback", True)])       # the right bytes, then an error
def test_a_failed_run_is_never_reported_as_a_backup_and_removes_nothing(box, fail, local_copy):
    old = box.configured().old_copy()
    done = box("run", FAIL=fail)
    assert done.returncode == 1 and "STOPPED" in done.stderr and "RESULT" not in done.stdout
    assert old.exists() and len(box.dumps()) == 1 + local_copy
    assert not (box.local / "last-success").exists() and box("status").returncode == 1


def test_status_fails_when_the_last_success_is_too_old(box):
    box.configured()
    box("run")
    record = box.local / "last-success"
    record.write_text(re.sub(r"^\d+", str(int(time.time()) - 27 * 3600), record.read_text()))
    late = box("status")
    assert late.returncode == 1 and "27 hours ago" in late.stdout and "too old" in late.stderr


def test_nothing_runs_before_setup(box):
    for command in ("run", "status", "restore-test"):
        done = box(command)
        assert done.returncode == 1 and "not set up yet" in done.stderr
    assert not (box.path / "calls").exists()


ANSWERS = ["a" * 32, "bucket-1", "K" * 32, "S" * 64, "AGE-SECRET-KEY-1GOOD"]


def test_setup_stores_no_backup_key_and_installs_a_daily_job_the_server_audit_accepts(box):
    done = box("setup", "db-1", answers=ANSWERS)
    assert done.returncode == 0 and "RESULT: backup_complete" in done.stdout, done.stdout
    assert "S" * 64 not in done.stdout and done.stdout.count("AGE-SECRET-KEY-1GOOD") == 1                       # shown once
    stored = "".join(p.read_text() for d in (box.conf, box.local) for p in d.iterdir() if p.is_file())
    assert "AGE-SECRET-KEY" not in stored and "secret_access_key = " + "S" * 64 in stored
    assert all(p.stat().st_mode & 0o077 == 0 for p in (box.conf, *box.conf.iterdir(), box.path / "installed"))
    cron = (box.path / "cron").read_text()
    assert re.search(r"(?m)^10 6 \* \* \* root \S+/installed run >> ", cron) and (box.path / "installed").read_text() == SCRIPT.read_text()
    assert not re.search(r"gateway|ibkr|@reboot", cron, re.I)          # gateway_startup_gate.py refuses such a cron file
    assert box("setup", "db-1", answers=ANSWERS).returncode == 1         # never replaces a key that backups depend on


@pytest.mark.parametrize("change,extra", [({4: "AGE-SECRET-KEY-1WRONG"}, {}), ({4: ""}, {}), ({}, {"FAIL": "login"}), ({0: "x"}, {}),
                                          ({1: "Bad/../name"}, {}), ({3: "short"}, {}), ({}, {"DB_STATE": "exited"})])
def test_setup_installs_nothing_when_an_answer_is_wrong(box, change, extra):
    done = box("setup", "db-1", answers=[change.get(i, a) for i, a in enumerate(ANSWERS)], **extra)
    assert done.returncode == 1 and "STOPPED" in done.stdout
    assert not any((box.path / name).exists() for name in ("installed", "cron", "conf/backup.conf", "local"))


def test_setup_needs_a_terminal(box):
    assert box("setup", "db-1").returncode == 1 and not (box.path / "cron").exists()


def test_the_restore_test_uses_the_off_server_copy_and_an_isolated_database(box):
    box.configured()
    box("run")
    for name in box.dumps():
        (box.local / name).unlink()                                    # the server's own copies are gone
    done = box("restore-test", answers=["AGE-SECRET-KEY-1GOOD"])
    assert done.returncode == 0 and "RESULT: restore_verified" in done.stdout, done.stdout
    assert (box.path / "calls.restored").read_text() == "DUMP of production\n"
    calls = (box.path / "calls").read_text().splitlines()
    assert [c for c in calls if " run -d --rm " in c and "--network none" in c] and calls[-1].startswith("docker rm -f -v olbos-restore-test-")
    assert not [c for c in calls if "pg_restore -U" in c and "olbos-restore-test-" not in c]          # never into production
    assert "AGE-SECRET-KEY-1GOOD" not in done.stdout


@pytest.mark.parametrize("answer,fail", [("AGE-SECRET-KEY-1WRONG", ""), ("AGE-SECRET-KEY-1GOOD", "restore"), ("", "login")])
def test_a_restore_that_does_not_work_says_so(box, answer, fail):
    box.configured()
    box("run")
    done = box("restore-test", answers=[answer], FAIL=fail)
    assert done.returncode == 1 and "STOPPED" in done.stdout and "RESULT" not in done.stdout


def test_the_script_never_deletes_off_the_server():
    code = "\n".join(x for x in SCRIPT.read_text().splitlines() if not x.lstrip().startswith("#"))
    assert set(re.findall(r"\bremote (\w+)", code)) == {"copyto", "cat", "lsf"}
    assert re.findall(r"docker (?:rm|stop|kill|restart|volume)[^\n]*", code) == ["docker rm -f -v '$box' >/dev/null 2>&1 || true; rm -rf -- '$WORK'\" EXIT"]
