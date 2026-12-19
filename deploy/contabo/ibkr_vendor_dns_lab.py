"""OPS-4 item 2 / D1: one bounded, manually approved hosted-runner capture.

Never run on either production server. Never use a real account or credentials.
The production startup lock is not a caller of this lab.
"""
import json
import os
import pathlib
import re
import select
import subprocess
import sys
import tempfile
import time

from ibkr_dns_capture import QUERY, SERVER

IMAGE = "ghcr.io/gnzsnz/ib-gateway@sha256:5b91c20fcf1f4fd6374ed18e1999ac0947b0824e286425bcc8d01fe4ea6c47bf"
VENDOR = "/home/ibgateway/scripts/run.sh"
DUMMY = "offline-lab-invalid"
CONTROL = "ops4-control.invalid"
SECONDS = 90
CONTROLS_APPROVAL = "D1-CONTROLS-ONLY"
VENDOR_APPROVAL = "D1-OFFLINE-ONCE"


def require_runner(env, uid):
    if (uid != 0 or env.get("GITHUB_ACTIONS") != "true"
            or env.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_RUN_ATTEMPT") != "1"
            or env.get("OPS4_DNS_CAPTURE_APPROVAL") not in (CONTROLS_APPROVAL, VENDOR_APPROVAL)):
        raise RuntimeError("approved hosted manual capture only")
    return env["OPS4_DNS_CAPTURE_APPROVAL"] == VENDOR_APPROVAL


def check_container(info, image_id):
    host = info["HostConfig"]
    state = info["State"]
    drops = {x.removeprefix("CAP_") for x in host.get("CapDrop") or []}
    opts = host.get("SecurityOpt") or []
    env = dict(x.split("=", 1) for x in info["Config"]["Env"])
    checks = (
        info["Image"] == image_id, state["Running"] is True, state["Pid"] > 1,
        host["NetworkMode"] == "none",
        set(info["NetworkSettings"]["Networks"]) == {"none"},
        host["RestartPolicy"]["Name"] == "no", host["Privileged"] is False,
        not host.get("CapAdd"), {"NET_ADMIN", "NET_RAW"} <= drops,
        len(opts) == 1 and opts[0] in ("no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"),
        not host.get("PortBindings"), not host.get("Binds"),
        host.get("PidMode") != "host", host.get("IpcMode") != "host",
        all(m["Type"] == "volume" for m in info["Mounts"]),
        info["Config"]["Healthcheck"]["Test"] == ["NONE"],
        host["Dns"] == ["127.0.0.1"],
        env.get("TWS_USERID") == DUMMY, env.get("TWS_PASSWORD") == DUMMY,
        env.get("TWS_PASSWORD_FILE") == "", env.get("TWS_USERID_FILE") == "",
        env.get("READ_ONLY_API") == "yes", env.get("TRADING_MODE") == "paper",
    )
    if not all(checks):
        raise RuntimeError("offline container verification failed")
    return state["Pid"]


def decode_record(line):
    proto, wire = line.split()
    data = bytes.fromhex(wire)
    if proto not in ("UDP", "TCP") or len(data) < 17 or data[4:6] != b"\x00\x01":
        raise ValueError("invalid DNS capture")
    labels = []
    offset = 12
    while offset < len(data):
        length = data[offset]
        offset += 1
        if length == 0:
            break
        if length > 63 or offset + length > len(data):
            raise ValueError("malformed DNS question")
        label = data[offset:offset+length].decode("ascii")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", label):
            raise ValueError("unexpected DNS label")
        labels.append(label.lower())
        offset += length
    else:
        raise ValueError("unterminated DNS question")
    name = ".".join(labels)
    if not name or len(name) > 253 or offset + 4 > len(data):
        raise ValueError("malformed DNS name")
    return proto, name


def observation_records(lines):
    """Preserve valid observations even when another packet is undecodable."""
    records, malformed = set(), []
    for line in lines:
        try:
            records.add(decode_record(line))
        except (ValueError, UnicodeError):
            # Only hex from the sink is emitted, never arbitrary log text.
            match = re.fullmatch(r"(UDP|TCP) ([0-9a-fA-F]*)", line)
            malformed.append(f"{match[1]} {match[2]}" if match else "invalid record format")
    return sorted(records), malformed


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, timeout=30, **kwargs)


def main():
    launch_vendor = require_runner(os.environ, os.geteuid())
    docker = ["docker", "--host", "unix:///var/run/docker.sock"]
    def d(*args, **kw):
        return run(*docker, *args, **kw)
    def out(*args):
        return run(*args, capture_output=True).stdout.strip()

    # Pulling the immutable image is a separate preparation action, not a
    # vendor process. The workflow does it before this script.
    image = json.loads(d("image", "inspect", IMAGE, capture_output=True).stdout)[0]
    if image["Os"] != "linux" or image["Architecture"] != "amd64" or IMAGE not in image["RepoDigests"]:
        raise RuntimeError("wrong pinned image or platform")
    with tempfile.TemporaryDirectory(prefix="ops4-vendor-dns-") as directory:
        capture = pathlib.Path(directory) / "capture.log"
        capture.touch(mode=0o600)
        # The sink enters the isolated netns as root, then permanently drops
        # privileges before executing the DNS parser. Only its log is writable.
        os.chown(capture, 65534, 65534)
        os.chmod(directory, 0o711)
        cid = None
        sink = None
        vendor = None
        try:
            cid = d("run", "--detach", "--pull=never", "--network=none",
                    "--dns=127.0.0.1", "--dns-search=.", "--restart=no",
                    "--cap-drop=NET_ADMIN", "--cap-drop=NET_RAW",
                    "--security-opt=no-new-privileges=true", "--no-healthcheck",
                    "--memory=2g", "--pids-limit=512",
                    "--env", "TWS_USERID="+DUMMY, "--env", "TWS_PASSWORD="+DUMMY,
                    "--env", "TWS_PASSWORD_FILE=", "--env", "TWS_USERID_FILE=",
                    "--env", "TRADING_MODE=paper", "--env", "READ_ONLY_API=yes",
                    "--env", "DUAL_MODE=no", "--env", "GATEWAY_OR_TWS=gateway",
                    "--env", "TWOFA_TIMEOUT_ACTION=exit",
                    "--env", "RELOGIN_AFTER_TWOFA_TIMEOUT=no",
                    "--env", "EXISTING_SESSION_DETECTED_ACTION=secondary",
                    "--env", "VNC_SERVER_PASSWORD=", "--env", "CUSTOM_CONFIG=no",
                    "--entrypoint", "/bin/sh", IMAGE, "-c", "exec sleep 600",
                    capture_output=True).stdout.strip()
            if not re.fullmatch(r"[a-f0-9]{64}", cid):
                raise RuntimeError("invalid disposable container identity")

            def attest():
                info = json.loads(d("inspect", "--type", "container", cid,
                                    capture_output=True).stdout)[0]
                if info["Id"] != cid:
                    raise RuntimeError("container identity mismatch")
                pid = check_container(info, image["Id"])
                prefix = ("nsenter", "-t", str(pid), "-n")
                identity = os.readlink(f"/proc/{pid}/ns/net")
                if identity == os.readlink("/proc/self/ns/net"):
                    raise RuntimeError("host network namespace")
                links = json.loads(out(*prefix, "ip", "-j", "link"))
                if {x["ifname"] for x in links} != {"lo"}:
                    raise RuntimeError("unexpected interface")
                for fam in ("-4", "-6"):
                    if out(*prefix, "ip", fam, "route", "show", "table", "main"):
                        raise RuntimeError("unexpected route")
                conf = d("exec", cid, "cat", "/etc/resolv.conf",
                         capture_output=True).stdout
                if [x.split() for x in conf.splitlines() if x.startswith("nameserver")] != [["nameserver", "127.0.0.1"]]:
                    raise RuntimeError("resolver is not loopback-only")
                return prefix, identity

            prefix, identity = attest()
            sink = subprocess.Popen([*prefix, "setpriv", "--reuid=65534", "--regid=65534",
                                     "--clear-groups", "--inh-caps=-all", "--ambient-caps=-all",
                                     "--bounding-set=-all", "--no-new-privs",
                                     sys.executable, "-u", "-c", SERVER, str(capture)],
                                    stdout=subprocess.PIPE, text=True)
            if not select.select([sink.stdout], [], [], 5)[0] or sink.stdout.readline().strip() != "ready":
                raise RuntimeError("local sink failed")
            for proto in ("UDP", "TCP"):
                run(*prefix, sys.executable, "-c", QUERY, "127.0.0.1", CONTROL, proto)
            observed = [decode_record(x) for x in capture.read_text().splitlines()]
            if set(observed) != {("TCP", CONTROL), ("UDP", CONTROL)}:
                raise RuntimeError("capture positive control failed")
            capture.write_text("")
            if attest() != (prefix, identity):
                raise RuntimeError("namespace changed")
            print("PASS offline namespace and TCP/UDP DNS capture controls", flush=True)

            if not launch_vendor:
                print("CONTROLS ONLY: vendor entrypoint not invoked", flush=True)
                return

            # Only this explicit, bounded step invokes vendor startup.
            vendor = subprocess.Popen([*docker, "exec", cid, VENDOR],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + SECONDS
            while time.monotonic() < deadline and vendor.poll() is None:
                if attest() != (prefix, identity) or sink.poll() is not None:
                    raise RuntimeError("capture isolation drift")
                time.sleep(2)
            if attest() != (prefix, identity) or sink.poll() is not None:
                raise RuntimeError("final isolation or capture check failed")
            # Stop the entire disposable container, not just docker exec.
            d("rm", "-f", "-v", cid, capture_output=True)
            cid = None
            vendor.wait(timeout=10)
            sink.terminate()
            sink.wait(timeout=5)
            sink = None
            records, malformed = observation_records(capture.read_text().splitlines())
            for record in malformed:
                print(f"UNDECODED {record}")
            for proto, name in records:
                print(f"OBSERVED {proto} {name}")
            if not records:
                raise RuntimeError("INCONCLUSIVE: no vendor DNS questions captured")
            print("PRE-AUTH OBSERVATION ONLY: dummy credentials and NXDOMAIN; no destination approval or login proof")
            print("Owner must independently verify every proposed name; G3 also requires a separate authorized live capture.")
        finally:
            if cid is not None:
                d("rm", "-f", "-v", cid, capture_output=True)
            if vendor is not None and vendor.poll() is None:
                vendor.terminate()
                vendor.wait(timeout=10)
            if sink is not None:
                sink.terminate()
                sink.wait(timeout=5)


if __name__ == "__main__":
    main()
