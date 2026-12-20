"""OPS-4 item 2 / G3 / D1: manually dispatched hosted-runner offline DNS lab.

Two approvals, two workflows, two protected environments:

* ``D1-CONTROLS-ONLY``: namespace and DNS-sink controls. The vendor process is
  never started.
* ``D1-OFFLINE-ONCE``: the same controls, then the vendor ``run.sh`` is started
  ONCE inside the same ``--network=none`` container, with dummy credentials,
  while an unprivileged loopback DNS sink records every name it resolves. The
  container (and so the vendor process) is force-removed at the end of a fixed
  window. Output is the list of observed names; nothing is derived or applied
  automatically.

Names only: a literal IP address is never resolved, so it is invisible here
(it is covered by the G2 address allowlist, not by this capture).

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
DUMMY = "offline-lab-invalid"
CONTROL = "ops4-control.invalid"
CONTROLS_APPROVAL = "D1-CONTROLS-ONLY"
VENDOR_APPROVAL = "D1-OFFLINE-ONCE"
VENDOR_CMD = "/home/ibgateway/scripts/run.sh"  # image Cmd; Entrypoint is null
# Option A experiment (G2_ALLOWLIST_OPTIONS.md): optionally seed the remembered server, as the Hetzner gateway has it, into a fresh
# settings file BEFORE the vendor starts, to learn whether the names it asks for change. The two values are constants here (never
# inputs); only the section the owner's file shows them under is chosen, from a closed list. No secret is involved.
SEED_PEER, SEED_REGION = "cdc1.ibllc.com:4001", "usr"
SEED_SECTIONS = ("Communication", "Logon", "IBGateway")
JTS_DIR, JTS_INI = "/home/ibgateway/Jts", "/home/ibgateway/Jts/jts.ini"
SEED_SCRIPT = 'set -e; [ ! -e "$2" ]; mkdir -p "$1"; printf "[%s]\\nPeer=%s\\nRegion=%s\\n" "$3" "$4" "$5" > "$2"'
READBACK_SCRIPT = 'grep -E "^(Peer|Region)=" "$1" 2>/dev/null || true'
_JTS_LINE = re.compile(r"(Peer|Region)=[A-Za-z0-9._:-]{1,80}")
WINDOW_SECONDS = 150
POLL_SECONDS = 5
MAX_CAPTURE_BYTES = 4 * 1024 * 1024


def require_runner(env, uid):
    if (uid != 0 or env.get("GITHUB_ACTIONS") != "true"
            or env.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_RUN_ATTEMPT") != "1"
            or env.get("OPS4_DNS_CAPTURE_APPROVAL") not in (CONTROLS_APPROVAL, VENDOR_APPROVAL)):
        raise RuntimeError("approved hosted manual run only")
    return "vendor" if env["OPS4_DNS_CAPTURE_APPROVAL"] == VENDOR_APPROVAL else "controls"


def check_container(info, image_id):
    host = info["HostConfig"]
    state = info["State"]
    drops = {x.removeprefix("CAP_") for x in host.get("CapDrop") or []}
    opts = host.get("SecurityOpt") or []
    env = dict(x.split("=", 1) for x in info["Config"]["Env"])
    checks = (
        info["Image"] == image_id, state["Running"] is True, state["Pid"] > 1,
        info["Config"]["Entrypoint"] == ["/bin/sh"],
        info["Config"]["Cmd"] == ["-c", "exec sleep 600"],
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
    if (not name or len(name) > 253 or offset + 4 != len(data)
            or data[2] & 0xf8 or data[6:12] != bytes(6) or data[-2:] != b"\x00\x01"):
        raise ValueError("malformed DNS name")
    return proto, name


QTYPES = {1: "A", 28: "AAAA", 5: "CNAME", 15: "MX", 16: "TXT", 6: "SOA", 2: "NS", 12: "PTR", 33: "SRV", 65: "HTTPS"}


def question_type(line):
    """Textual QTYPE of a record already accepted by decode_record (unknown types stay numeric)."""
    code = int.from_bytes(bytes.fromhex(line.split()[1])[-4:-2], "big")
    return QTYPES.get(code, f"TYPE{code}")


def observed_names(capture_text):
    """Summarise a capture log. Malformed records are counted, never dropped silently."""
    names, protocols, total, malformed, qtypes = set(), set(), 0, 0, {}
    for line in capture_text.splitlines():
        total += 1
        try:
            proto, name = decode_record(line)
            qtype = question_type(line)
        except (ValueError, UnicodeDecodeError):
            malformed += 1
            continue
        if name != CONTROL:
            names.add(name)
            protocols.add(proto)
            qtypes.setdefault(name, set()).add(qtype)
    return {"names": sorted(names), "protocols": sorted(protocols), "queries": total, "malformed": malformed,
            "qtypes": {n: sorted(t) for n, t in sorted(qtypes.items())}}


def seed_settings(env, mode):
    """(seed mode, section) from the environment, validated. Seeding is only meaningful for the vendor run."""
    seed = env.get("OPS4_SEED_PEER", "none") or "none"
    section = env.get("OPS4_SEED_SECTION", "Communication") or "Communication"
    if seed not in ("none", "seeded") or section not in SEED_SECTIONS or (seed == "seeded" and mode != "vendor"):
        raise RuntimeError("unsupported seed settings")
    return seed, section


def seed_summary(seed, section):
    seeded = seed == "seeded"
    return {"mode": seed, "section": section if seeded else None, "peer": SEED_PEER if seeded else None, "region": SEED_REGION if seeded else None}


def seed_jts(docker, cid, section):
    """Write the two seed lines into a NEW settings file (never overwriting one) before the vendor process starts."""
    if section not in SEED_SECTIONS:
        raise RuntimeError("unsupported seed section")
    docker("exec", cid, "sh", "-c", SEED_SCRIPT, "sh", JTS_DIR, JTS_INI, section, SEED_PEER, SEED_REGION)


def jts_peer_region(docker, cid):
    """Only the Peer/Region lines of the settings file as the vendor left it (the rest may hold anything and is never read out)."""
    out = docker("exec", cid, "sh", "-c", READBACK_SCRIPT, "sh", JTS_INI, capture_output=True).stdout
    return [ln if _JTS_LINE.fullmatch(ln) else "(unexpected line)" for ln in out.splitlines()[:10]]


def vendor_window(docker, cid, capture, attest, sink, sleep=time.sleep, clock=time.monotonic):
    """Start the vendor command once, then watch for a fixed window.

    ``attest`` re-verifies the offline namespace on every poll; any drift, or a
    dead sink, aborts. The caller removes the container, ending the vendor.
    """
    docker("exec", "--detach", cid, VENDOR_CMD)
    deadline = clock() + WINDOW_SECONDS
    while clock() < deadline:
        sleep(POLL_SECONDS)
        attest()
        if sink.poll() is not None:
            raise RuntimeError("sink died during vendor window")
        if capture.stat().st_size > MAX_CAPTURE_BYTES:
            raise RuntimeError("capture log exceeded size cap")
    processes = docker("top", cid, "-eo", "pid,user,comm", capture_output=True).stdout
    return {**observed_names(capture.read_text()), "window_seconds": WINDOW_SECONDS, "vendor_cmd": VENDOR_CMD,
            "processes": processes.splitlines(), "jts_peer_region_after": jts_peer_region(docker, cid)}


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, timeout=30, **kwargs)


def main():
    mode = require_runner(os.environ, os.geteuid())
    seed, section = seed_settings(os.environ, mode)
    result = None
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
            if attest() != (prefix, identity) or sink.poll() is not None:
                raise RuntimeError("final namespace or sink check failed")
            print("PASS offline namespace and TCP/UDP DNS capture controls", flush=True)
            if mode == "controls":
                print("CONTROLS ONLY: vendor entrypoint not invoked", flush=True)
            else:
                if seed == "seeded":
                    seed_jts(d, cid, section)
                result = {**vendor_window(d, cid, capture, attest, sink), **provenance(os.environ), "seed": seed_summary(seed, section)}
                if attest() != (prefix, identity):
                    raise RuntimeError("namespace changed during vendor window")
        finally:
            try:
                if cid is not None:
                    d("rm", "-f", "-v", cid, capture_output=True)
                    if subprocess.run([*docker, "inspect", "--type", "container", cid],
                                      capture_output=True, timeout=30).returncode == 0:
                        raise RuntimeError("vendor container still present after removal")
            finally:
                if sink is not None:
                    sink.terminate()
                    sink.wait(timeout=5)
    if result is not None:
        report(result)


def provenance(env):
    """Run identity inside the artifact, so a review can require controls and capture to come from one run."""
    keys = {"run_id": "GITHUB_RUN_ID", "sha": "GITHUB_SHA", "approval": "OPS4_DNS_CAPTURE_APPROVAL",
            "attempt": "GITHUB_RUN_ATTEMPT", "ref": "GITHUB_REF"}
    return {"provenance": {"image": IMAGE, **{k: env.get(v, "") for k, v in keys.items()}}}


def report(result):
    text = json.dumps(result, indent=2, sort_keys=True)
    print(text, flush=True)
    path = os.environ.get("OPS4_CAPTURE_OUTPUT")
    if path:
        pathlib.Path(path).write_text(text + "\n")
    if not result["names"]:
        raise RuntimeError("no vendor DNS observed: capture inconclusive, not evidence of no names")


if __name__ == "__main__":
    main()
