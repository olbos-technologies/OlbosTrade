"""The quarantine unit's dependency graph under real systemd, on disposable CI only.

The repository unit is enabled (runtime links only) against stand-in Docker service and socket units, with its ExecStart
replaced by a marker. Real Docker is never touched and no rule is loaded. It checks that a standalone service start and a
standalone socket start each pull the unit in first, that a later start runs it again, and that a failing quarantine does
not stop the service. It is not a reboot proof.
"""
import os
import subprocess
import tempfile
import uuid
from pathlib import Path


def run(*args, check=True):
    r = subprocess.run(args, text=True, capture_output=True, timeout=60)
    if check and r.returncode != 0:
        raise AssertionError((args, r.stdout, r.stderr))
    return r


def main():
    if os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("disposable hosted runner required")
    if Path("/proc/1/comm").read_text().strip() != "systemd":
        raise RuntimeError("systemd required")
    token = "qboot-" + uuid.uuid4().hex[:12]
    quarantine, service, socket = f"{token}-quarantine.service", f"{token}-docker.service", f"{token}-docker.socket"
    root = Path("/run/systemd/system")
    template = (Path(__file__).resolve().parent / "olbos-quarantine.service").read_text()
    exec_line = "ExecStart=/usr/bin/python3 -I /usr/local/lib/olbos/contabo/quarantine_boot.py"
    assert template.count(exec_line) == 1

    with tempfile.TemporaryDirectory(prefix=token + "-") as folder:
        log, fail = Path(folder) / "log", Path(folder) / "fail"
        unit = template.replace(exec_line, f"ExecStart=/bin/sh -c 'sleep 1; echo quarantine >> {log}; test ! -e {fail}'")
        unit = unit.replace("docker.service", service).replace("docker.socket", socket)
        files = {
            quarantine: unit,
            service: f"[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStart=/bin/sh -c 'echo service >> {log}'\n",
            socket: f"[Socket]\nListenStream={folder}/stand-in.sock\n",
        }

        def entries():
            return log.read_text().split() if log.exists() else []

        def reset():
            run("systemctl", "stop", socket, service, quarantine, check=False)
            run("systemctl", "reset-failed", socket, service, quarantine, check=False)
            log.unlink(missing_ok=True)

        try:
            for name, text in files.items():
                path = root / name
                if path.exists():
                    raise RuntimeError("unit collision")
                path.write_text(text)
            run("systemctl", "daemon-reload")
            run("systemctl", "enable", "--runtime", quarantine)
            verify = run("systemd-analyze", "verify", str(root / quarantine), str(root / service), str(root / socket), check=False)
            assert "ordering cycle" not in verify.stderr.lower(), verify.stderr

            run("systemctl", "start", service)
            assert entries() == ["quarantine", "service"], entries()
            print("PASS a standalone service start runs the quarantine first", flush=True)

            run("systemctl", "stop", service)
            run("systemctl", "start", service)
            assert entries() == ["quarantine", "service"] * 2, entries()
            print("PASS a later start runs the quarantine again", flush=True)

            reset()
            run("systemctl", "start", socket)
            assert entries() == ["quarantine"], entries()
            print("PASS a standalone socket start runs the quarantine before the socket listens", flush=True)

            reset()
            fail.touch()
            run("systemctl", "start", service)
            assert entries() == ["quarantine", "service"], entries()
            assert run("systemctl", "is-failed", quarantine, check=False).stdout.strip() == "failed"
            assert run("systemctl", "is-active", service, check=False).stdout.strip() == "active"
            print("PASS a failing quarantine is visible and does not stop the service", flush=True)
            print("PASS quarantine boot unit dependency graph under real systemd", flush=True)
        finally:
            reset()
            run("systemctl", "disable", "--runtime", quarantine, check=False)
            for name in files:
                (root / name).unlink(missing_ok=True)
            run("systemctl", "daemon-reload", check=False)


if __name__ == "__main__":
    main()
