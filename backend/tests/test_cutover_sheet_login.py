"""The operator sheet's sign-in, read and sign-out scripts, run end to end against a local server that requires a session."""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SHEET = (ROOT / "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md").read_text()
SCRIPTS = dict(re.findall(r"```bash\n# FILE: ([\w.-]+)\n(.*?)```", SHEET, re.S))
PASSWORD, ACCOUNT, TOKEN = "synthetic pass w'ord", "DU0000000", "synthetic-token"


class Api(BaseHTTPRequestHandler):
    seen: list = []
    live: set = set()
    authoritative = True
    logout_works = True
    logins = 0

    def log_message(self, *a):
        pass

    def reply(self, code, body, cookie=None):
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", f"olbos_session={cookie}; HttpOnly; Path=/")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw) if raw else None
        signed = (self.headers.get("Cookie") or "").removeprefix("olbos_session=") in self.live
        type(self).seen.append((self.path, signed, body))
        if self.path == "/api/auth/login":
            if body["password"] != PASSWORD:
                return self.reply(401, {})
            type(self).logins += 1
            token = TOKEN if self.logins == 1 else f"{TOKEN}-{self.logins}"
            self.live.add(token)
            return self.reply(200, {}, token)
        if not signed:
            return self.reply(401, {})
        if self.path == "/api/auth/logout":
            if not self.logout_works:
                return self.reply(503, {"ok": False})
            self.live.discard(self.headers["Cookie"].removeprefix("olbos_session="))
            return self.reply(200, {"ok": True})
        return self.reply(200, {"authoritative": self.authoritative, "reasons": [], "fingerprint": "f" * 64, "positions": 1,
                                "resting_orders": 1, "unprotected_positions": [], "orphan_orders": []})


@pytest.fixture
def box(tmp_path):
    Api.seen, Api.live, Api.authoritative, Api.logout_works, Api.logins = [], set(), True, True, 0
    server = HTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = tmp_path / "session"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(f'#!/bin/bash\necho "$*" >> {tmp_path}/argv.log\n[ "$1" = exec ] || exit 9\nshift; [ "$1" = -i ] && shift; shift\nexec "$@"\n')
    (bin_dir / "docker").chmod(0o755)

    def run(name, *args, stdin="", session_path=None):
        text = SCRIPTS[name].replace("127.0.0.1:8000", f"127.0.0.1:{server.server_port}").replace("/tmp/cutover-session", str(session_path or session))
        script = tmp_path / name
        script.write_text(text)
        return subprocess.run(["bash", str(script), *args], input=stdin, capture_output=True, text=True, timeout=30,
                              env={"PATH": f"{bin_dir}:/usr/bin:/bin", "CUTOVER_WORK": str(tmp_path / "work"), "SECRET_KEY": "k"})
    yield run, session, tmp_path
    server.shutdown()
    server.server_close()


def test_sign_in_read_and_sign_out_leave_no_session_and_print_no_secret(box):
    run, session, tmp = box
    login = run("a0-login.sh", stdin=f"owner@example.com\n{PASSWORD}\n")
    assert login.returncode == 0 and session.read_text() == TOKEN and oct(session.stat().st_mode & 0o777) == "0o600", login.stderr
    read = run("read-reconciliation.sh", "hetzner", stdin=f"{ACCOUNT}\n")
    saved = tmp / "work" / "reconciliation-hetzner.json"
    assert read.returncode == 0 and json.loads(saved.read_text())["verdict"]["fingerprint"] == "f" * 64, read.stderr
    assert isinstance(json.loads(saved.read_text())["read_at"], int) and oct(saved.stat().st_mode & 0o777) == "0o600"
    assert Api.seen[-1] == ("/api/risk/reconciliation/authoritative", True, {"expected_account": ACCOUNT, "attestation": None})
    out = run("a0-logout.sh")
    assert out.returncode == 0 and not session.exists() and not Api.live, out.stderr
    everything = login.stdout + login.stderr + read.stdout + read.stderr + out.stdout + out.stderr + (tmp / "argv.log").read_text()
    # argv.log holds the program text each script hands to python: none of the three values may appear in it or in any output
    for secret in (PASSWORD, ACCOUNT, TOKEN):
        assert secret not in everything


def test_a_wrong_password_an_unsigned_read_and_a_doubtful_verdict_all_stop(box):
    run, session, tmp = box
    refused = run("a0-login.sh", stdin="owner@example.com\nwrong\n")
    assert refused.returncode != 0 and "HARD STOP" in refused.stderr and not session.exists()
    assert run("read-reconciliation.sh", "hetzner", stdin=f"{ACCOUNT}\n").returncode != 0
    run("a0-login.sh", stdin=f"owner@example.com\n{PASSWORD}\n")
    Api.authoritative = False
    doubtful = run("read-reconciliation.sh", "contabo-1", stdin=f"{ACCOUNT}\n")
    assert doubtful.returncode != 0 and not (tmp / "work" / "reconciliation-contabo-1.json").exists()
    assert run("read-reconciliation.sh", "elsewhere").returncode == 2


def test_a_second_sign_in_is_refused_before_it_reaches_the_server(box):
    run, session, _ = box
    creds = f"owner@example.com\n{PASSWORD}\n"
    assert run("a0-login.sh", stdin=creds).returncode == 0
    again = run("a0-login.sh", stdin=creds)
    assert again.returncode != 0 and "run a0-logout.sh first" in again.stderr
    assert Api.logins == 1 and Api.live == {TOKEN} and session.read_text() == TOKEN
    session.unlink()
    session.symlink_to(session.parent / "nowhere")                                     # a dangling link counts as existing
    assert run("a0-login.sh", stdin=creds).returncode != 0 and Api.logins == 1


@pytest.mark.parametrize("revoke_works", [True, False])
def test_a_session_that_cannot_be_saved_is_revoked_or_named(box, revoke_works):
    run, _, tmp = box
    Api.logout_works = revoke_works
    done = run("a0-login.sh", stdin=f"owner@example.com\n{PASSWORD}\n", session_path=tmp / "no-such-dir" / "session")
    assert done.returncode != 0 and "HARD STOP" in done.stderr
    assert (Api.live == set()) is revoke_works
    assert ("neither saved nor revoked" in done.stderr) is (not revoke_works)


def test_a_failed_sign_out_keeps_the_file_so_the_backend_cannot_be_stopped(box):
    run, session, _ = box
    run("a0-login.sh", stdin=f"owner@example.com\n{PASSWORD}\n")
    Api.logout_works = False
    out = run("a0-logout.sh")
    assert out.returncode != 0 and session.read_text() == TOKEN and Api.live == {TOKEN}


def test_the_preflight_waives_no_failure():
    flat = " ".join(SHEET.split())
    assert "No `FAIL` is excused" in flat and "run `a0-login.sh` first, then the collector" in flat
    assert "that is expected, and is cleared only by" not in flat


def test_the_freeze_and_snapshot_send_the_session_and_the_backend_cannot_stop_while_signed_in():
    for name in ("a2-snapshot.sh", "a3-freeze.sh"):
        assert "/tmp/cutover-session" in SCRIPTS[name] and "**signed" in SCRIPTS[name], name
    stop = SCRIPTS["a4-stop-backend.sh"]
    assert stop.index("test ! -e /tmp/cutover-session") < stop.index("stop backend")
    part_a = SHEET[SHEET.index("## Part A"):SHEET.index("## Part B")]
    assert part_a.index("read-reconciliation.sh hetzner") < part_a.index("# FILE: a4-stop-backend.sh")
