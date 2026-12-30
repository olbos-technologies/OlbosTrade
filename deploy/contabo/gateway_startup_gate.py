#!/usr/bin/env python3
"""G4 startup safeguards for the Contabo IBKR Gateway: a read-only bypass audit and a fail-closed manual-start gate.

OWNER DECISION D2: after any reboot the gateway stays DOWN until an operator starts it deliberately. "Nothing automatic can start
it" must be demonstrated, not assumed, so this module has two subcommands and neither starts anything.

  audit  Read-only. AUTOMATED checks of the startup-bypass inventory in MIGRATION_WORKPLAN_2026-12-19.md: the manual-start marker
         (lstat, root-owned, not group/other-writable, parent directory root-owned and not writable by others), no gateway container
         (identified by NAME, by IMAGE, or by being named in a Coolify label) with a restart policy other than exactly `no`, no
         Coolify-owned gateway, no enabled ops46/ibkr/gateway systemd unit, no gateway/ibkr cron or timer (the invoking user's
         crontab, /etc/crontab, /etc/cron.*, /var/spool/cron), no queued `at` job, no gateway/docker-start content in rc.local, init.d,
         profile.d or the systemd system/user trees (including *.wants links), no lingering systemd user, no second Docker context, no peer container that mounts the Docker socket, the host root or a system path (symlinks resolved) or could escape to the
         host (privileged, host pid/user namespace, escape capability), and no Docker API listener beyond the default local socket
         (daemon.json, docker unit and drop-ins). Peer problems are counted by fixed reason code, never by container id. Any command that fails, times out or prints something unexpected is a
         FAIL. The audit is NOT an all-clear: it prints the checks it cannot perform (renamed wrapper scripts, other deployment
         mechanisms, Coolify's own scheduler, anything not matching the keywords) as MANUAL lines.

  gate   Verifies the effective configuration a start would rely on and reports what is wrong. IN THIS CHANGE IT ALWAYS ENDS IN
         REFUSED, whatever it finds: it prints no start command and starts nothing. The isolation design it must verify (the gateway
         sharing the idle holder's network namespace, with the namespace-local policy installed in it) is not wired in the
         repository yet — the pinned Compose file attaches the gateway to the broker and egress networks — and starting the vendor
         process is an activation step needing the owner's separate approval and a reviewed change. The checks it runs are real and
         can only make a future start harder: the audit passes; the host nft policy and the namespace-local policy fingerprints equal
         the approved ones; the holder is running, healthy, `restart=no`; the gateway joins exactly the holder's network namespace,
         is `created` and never started, unprivileged, no added capabilities, NET_ADMIN and NET_RAW dropped, no published ports, a
         digest-pinned image equal to the Compose pin, the paper/read-only/secondary environment; and a root-owned approval binds the
         policy fingerprints, image digest, entrypoint/command digest AND a digest of the whole effective configuration (HostConfig,
         the defining parts of Config, resolved mounts) of both the gateway and the holder, so a field no individual check looks at
         still breaks the approval. The gateway (never the holder) may carry exactly ONE bind: its password secret, destination
         /run/secrets/ibkr_password, read-only, private propagation, source a single-link regular file reached through no symlink, owned by the image user (1000),
         mode 0400/0600, in a root-owned directory closed to group and others (file content never read; the source path is part of the
         approved digest). Explicit checks also reject a shared pid/ipc/user namespace, devices, a missing
         no-new-privileges and a mounted Docker socket or system path, for the holder as well as the gateway. `gate_stable` runs the
         gate twice and refuses on any difference in verified ids or digests; both subcommands hold an exclusive lock so a second
         operator cannot run concurrently. A later start tool must re-run all of this immediately before acting, on the verified ids.

Every command is matched against exact argv templates before it runs (no free-form flags, no shell), with a fixed environment.
Output contains only fixed labels and booleans: no container ids, environment values, secrets or raw command output.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat as statmod
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gateway_path_checks

import peer_risk
import reviewed_app_bind

MARKER = "/etc/olbos/gateway-manual-start"
APPROVED_POLICY = "/etc/olbos/gateway-policy.fingerprint"        # two lines: host=<sha256>, namespace=<sha256>; written by a reviewed step
START_APPROVAL = "/etc/olbos/gateway-start-approved"             # binds both fingerprints + image digest + command digest; absent in this change
SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
GATEWAY_NAME, HOLDER_NAME = "ibkr-gateway", "ibkr-namespace-holder"
START_LABEL = "a start is authorisable in this change (isolation design wired, owner activation approval)"   # the gate's unconditional last check
NFT_TABLES = (("inet", "olbos_ibkr_guard"), ("bridge", "olbos_ibkr_l2"))
NS_TABLE = ("inet", "olbos_ibkr_namespace")                      # installed INSIDE the holder's namespace (ibkr_namespace_policy.TABLE)
COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.coolify.ibkr.yml"
_ID = re.compile(r"^[0-9a-f]{12,64}$")
_FULL_ID = re.compile(r"^[0-9a-f]{64}$")
_DIGEST_IMAGE = re.compile(r"^[a-z0-9./_-]+@sha256:[0-9a-f]{64}$")
GATEWAY_WORDS = re.compile(r"gateway|ibkr|ib-gateway|gnzsnz", re.I)
REQUIRED_ENV = {"TRADING_MODE": "paper", "DUAL_MODE": "no", "GATEWAY_OR_TWS": "gateway", "READ_ONLY_API": "yes",
                "EXISTING_SESSION_DETECTED_ACTION": "secondary", "TWOFA_TIMEOUT_ACTION": "exit", "RELOGIN_AFTER_TWOFA_TIMEOUT": "no",
                "ALLOW_BLIND_TRADING": "no", "CUSTOM_CONFIG": "no"}
INSPECT_FORMATS = frozenset({
    "{{json .HostConfig.RestartPolicy}}", "{{json .Config.Labels}}", "{{.State.Running}} {{.State.Health.Status}}", "{{.Config.Image}}",
    "{{json .Config.Env}}", "{{.State.Status}}", "{{.Id}}", "{{.State.Pid}}", "{{.HostConfig.NetworkMode}}", "{{.HostConfig.Privileged}}",
    "{{json .HostConfig.CapAdd}}", "{{json .HostConfig.CapDrop}}", "{{json .HostConfig.PortBindings}}", "{{json .Config.Entrypoint}}",
    "{{json .Config.Cmd}}", "{{json .HostConfig}}", "{{json .Config}}", "{{json .Mounts}}", "{{.Image}}"})
CRON_DIRS = ("/etc/cron.d", "/etc/cron.hourly", "/etc/cron.daily", "/etc/cron.weekly", "/etc/cron.monthly",
             "/var/spool/cron", "/var/spool/cron/crontabs")
BOOT_SCRIPT_PATHS = ("/etc/rc.local", "/etc/init.d", "/etc/rc.d", "/etc/profile.d", "/etc/systemd/system", "/etc/systemd/user")
LINGER_DIR = "/var/lib/systemd/linger"
AT_SPOOL_DIRS = ("/var/spool/cron/atjobs", "/var/spool/at", "/var/spool/atjobs")      # where `at` keeps queued jobs (absent when `at` is not installed)
DOCKER_CONTEXT_DIRS = ("/root/.docker/contexts/meta",)
MANUAL_CHECKS = (
    "a renamed wrapper script, unit or container that does not contain 'gateway' or 'ibkr' in its name, image or content",
    "other deployment mechanisms (Coolify's own scheduler or redeploy hooks, any orchestrator)",
    "scheduled jobs of other users that this process cannot read, and anything started from a user's own login shell files",
    "that the host marker survives an operator mistake: its presence only blocks the repository's own scripts, not a manual docker start",
)


VOLUME_FORMAT = "[{{json .Driver}},{{json .Options}},{{json .Mountpoint}}]"
VOLUME_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,254}")


_PEER_DANGEROUS_ROOTS = ("/etc", "/proc", "/sys", "/dev", "/root", "/boot", "/usr", "/bin", "/sbin", "/lib", "/var/lib/docker")
_ESCAPE_CAPS = frozenset({"ALL", "SYS_ADMIN", "SYS_PTRACE", "SYS_MODULE", "SYS_RAWIO", "DAC_READ_SEARCH", "SYS_BOOT", "BPF", "MKNOD"})


def _bind_reason(source: str) -> str | None:
    """Why a PEER container's bind source could give it the host or the Docker API (None when it looks ordinary). The source is
    resolved through symlinks; one that cannot be resolved is itself a problem."""
    try:
        resolved = os.path.realpath(source, strict=True)
        is_socket = statmod.S_ISSOCK(os.stat(resolved).st_mode)
    except (OSError, ValueError):
        return "unresolvable_bind"
    if resolved in ("/", "/var", "/run", "/var/run") or resolved.endswith("/docker.sock") or is_socket:
        return "docker_socket_or_host_root"
    if any(resolved == r or resolved.startswith(r + "/") for r in _PEER_DANGEROUS_ROOTS):
        return "dangerous_host_path"
    return None


SECRET_DEST = "/run/secrets/ibkr_password"
# The pinned image runs as 1000:1000 (ibgateway) and a bind mount does not remap owners: a root-owned password is unreadable to it.
GATEWAY_UID = 1000


def _secret_bind_ok(m, owner_uid: int = 0, lstat=os.lstat) -> bool:
    """The gateway's ONE allowed bind: its password file, exactly as Compose renders a file secret. Read-only, destination fixed,
    private propagation, and the source is a regular file reached without any symlink, owned by the image's user, mode 0400/0600, a
    single link, in a root-owned directory closed to everyone else (so that no other host account can reach the file). Anything else (or a missing file, such as the unprovisioned placeholder) is
    rejected. The file's content is never read here."""
    if not isinstance(m, dict) or m.get("Type") != "bind" or m.get("Destination") != SECRET_DEST or m.get("RW") is not False:
        return False
    if m.get("Propagation") not in ("", None, "rprivate"):
        return False
    source = m.get("Source")
    if not (isinstance(source, str) and source.startswith("/") and "\0" not in source):
        return False
    try:
        st = lstat(source)
        if os.path.realpath(source, strict=True) != source:
            return False
    except (OSError, ValueError):
        return False
    parent = os.path.dirname(source)
    try:
        closed = not statmod.S_IMODE(lstat(parent).st_mode) & 0o077
    except OSError:
        return False
    return (statmod.S_ISREG(st.st_mode) and st.st_uid == GATEWAY_UID and statmod.S_IMODE(st.st_mode) in (0o400, 0o600)
            and st.st_nlink == 1 and closed and _trusted_dir(parent, owner_uid, lstat))


def _check_mounts(runner, mounts, *, strict, allow_secret=False, owner_uid: int = 0, lstat=os.lstat):
    """(verified mounts or None, reason code or None). Accept only plain local volumes on the two isolated containers (strict: no
    host binds at all); for peers (not strict) ordinary binds are accepted unless they could give the host or the Docker API."""
    if not isinstance(mounts, list):
        return None, "mounts_unreadable"
    verified = []
    secrets = 0
    for m in mounts:
        if not isinstance(m, dict) or not isinstance(m.get("Destination"), str):
            return None, "mounts_unreadable"
        if "docker.sock" in m["Destination"]:
            return None, "docker_socket_or_host_root"
        source = m.get("Source")
        if m.get("Type") == "volume":
            name = m.get("Name")
            if not isinstance(name, str) or not VOLUME_NAME.fullmatch(name):
                return None, "opaque_volume"
            meta = _json(runner(DOCKER + ["volume", "inspect", "-f", VOLUME_FORMAT, name]))
            if (not isinstance(meta, list) or len(meta) != 3 or meta[0] != "local" or meta[1] not in (None, {})
                    or not isinstance(source, str) or not source.startswith("/") or meta[2] != source):
                return None, "opaque_volume"
            verified.append({"mount": m, "volume": meta})
        elif m.get("Type") == "bind":
            if strict:
                if allow_secret and secrets == 0 and _secret_bind_ok(m, owner_uid, lstat):
                    secrets += 1
                    verified.append(m)
                    continue
                return None, "bind_forbidden"
            if not (isinstance(source, str) and source.startswith("/")):
                return None, "unresolvable_bind"
            reason = _bind_reason(source)
            if reason:
                return None, reason
            verified.append(m)
        elif m.get("Type") == "tmpfs":
            verified.append(m)
        else:
            return None, "unsupported_mount_type"
    return verified, None


def _verified_mounts(runner, mounts, *, strict, allow_secret=False, owner_uid: int = 0, lstat=os.lstat):
    return _check_mounts(runner, mounts, strict=strict, allow_secret=allow_secret, owner_uid=owner_uid, lstat=lstat)[0]


def _escape_reason(host_config) -> str | None:
    """Why a PEER container could escape to the host (and so start the gateway without any socket): privileged, host pid or user
    namespace, or a capability that grants host access."""
    if not isinstance(host_config, dict):
        return "hostconfig_unreadable"
    if host_config.get("Privileged") is not False:
        return "privileged"
    if host_config.get("PidMode") == "host":
        return "host_pid"
    if host_config.get("UsernsMode") == "host":
        return "host_userns"
    caps = host_config.get("CapAdd") or []
    if not isinstance(caps, list) or any(str(c).upper().removeprefix("CAP_") in _ESCAPE_CAPS for c in caps):
        return "escape_capability"
    return None


MARKER_DIR, BACKEND_MARKER_DEST = "/etc/olbos", "/host-olbos"
TRADING_APPROVAL = "/etc/olbos/trading-approval"            # the owner's switch; app/broker/write_guard.py reads it at every write
TRADING_CAPABLE = "/etc/olbos/gateway-trading-capable"      # the owner's choice of a Gateway that would accept orders


def backend_watch_only(env, lstat=os.lstat) -> bool:
    """The backend cannot write to the broker now: both flags exactly false, or the host-approval pair while no approval exists."""
    if not isinstance(env, list) or not all(isinstance(e, str) for e in env):
        return False
    flags = tuple([e.split("=", 1)[1] for e in env if e.startswith(key + "=")] for key in ("BROKER_WRITES_ENABLED", "EXECUTION_ENABLED"))
    if flags == (["false"], ["false"]):
        return True
    if flags != (["host-approval"], ["true"]):
        return False
    try:
        lstat(TRADING_APPROVAL)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False
_ROOT_USERS = ("", "root", "0")


def _own_bind(name, host_config, config, mounts, owner_uid: int = 0, lstat=os.lstat) -> str | None:
    """'gateway' or 'backend' when this container's ONE host bind is the one our reviewed Compose files give it, else None:

    * the Gateway's password file, exactly as `_secret_bind_ok` requires;
    * the backend's read-only view of the marker directory (it refuses to start without it), in a container that does not run as root.

    Everything else about the container must be ordinary, so nothing but that bind is excused."""
    if not (isinstance(host_config, dict) and isinstance(config, dict) and isinstance(mounts, list) and all(isinstance(m, dict) for m in mounts)):
        return None
    binds = [m for m in mounts if m.get("Type") == "bind"]
    if len(binds) != 1 or _escape_reason(host_config):
        return None
    bind = binds[0]
    if name == GATEWAY_NAME:
        role = "gateway" if _secret_bind_ok(bind, owner_uid, lstat) else None
    else:
        user = config.get("User")
        role = "backend" if (bind.get("Source") == MARKER_DIR and bind.get("Destination") == BACKEND_MARKER_DEST and bind.get("RW") is False
                             and bind.get("Propagation") in ("", None, "rprivate")
                             and isinstance(user, str) and user.split(":", 1)[0] not in _ROOT_USERS) else None
    if role is None:
        return None
    declared = host_config.get("Binds") or []
    if not isinstance(declared, list):
        return None
    rest = {**host_config, "Binds": [b for b in declared if str(b).split(":")[:2] != [bind["Source"], bind["Destination"]]]}
    return role if peer_risk.labels(rest, [m for m in mounts if m is not bind]) == [] else None


def own_containers(runner, rows, owner_uid: int = 0, lstat=os.lstat) -> frozenset:
    """Ids (as listed) of our own Gateway and backend whose only host bind is the reviewed one. Two backends are none: only one is planned."""
    found = {"gateway": [], "backend": []}
    for cid, name in rows or []:
        host_config, config, mounts = (_json(_inspect(runner, f, cid)) for f in ("{{json .HostConfig}}", "{{json .Config}}", "{{json .Mounts}}"))
        role = _own_bind(name, host_config, config, mounts, owner_uid, lstat)
        if role and _check_mounts(runner, [m for m in mounts if m.get("Type") != "bind"], strict=False)[1] is None:
            found[role].append(cid)
    return frozenset(cid for ids in found.values() if len(ids) == 1 for cid in ids)


DOCKER_DAEMON_JSON = "/etc/docker/daemon.json"
DOCKER_UNIT_PATHS = ("/lib/systemd/system/docker.service", "/usr/lib/systemd/system/docker.service", "/etc/systemd/system/docker.service",
                     "/etc/systemd/system/docker.service.d", "/etc/systemd/system/docker.socket.d", "/lib/systemd/system/docker.socket")
_API_EXPOSURE = re.compile(r"(?:-H|--host)[= ]+\S*(?:tcp://|0\.0\.0\.0|:2375|:2376)|ListenStream=(?!/(?:var/)?run/docker\.sock)\S+", re.I)


def _docker_api_exposure(daemon_json: str, unit_paths) -> tuple[list[str], bool]:
    """(reasons the Docker API may be reachable beyond the default local socket, whether anything existing was unreadable)."""
    reasons, unreadable = [], False
    try:
        raw = Path(daemon_json).read_text() if Path(daemon_json).exists() else ""
    except OSError:
        raw, unreadable = "", True
    if raw.strip():
        try:
            cfg = json.loads(raw)
            hosts = cfg.get("hosts") if isinstance(cfg, dict) else None
            if not isinstance(cfg, dict):
                reasons.append("daemon.json is not an object")
            elif hosts is not None and (not isinstance(hosts, list) or any(
                    not isinstance(h, str) or h not in ("fd://", "unix:///var/run/docker.sock") for h in hosts)):
                reasons.append("daemon.json hosts adds a listener")
        except ValueError:
            reasons.append("daemon.json is not valid JSON")
    for target in unit_paths:
        found, bad = _scan_for(Path(target), _API_EXPOSURE)
        unreadable = unreadable or bad
        if found:
            reasons.append("a docker unit or drop-in adds an API listener")
    return reasons, unreadable


def _scan_for(path: Path, pattern):
    found, unreadable = [], False
    try:
        if not path.exists():
            return found, unreadable
        entries = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    except OSError:
        return found, True
    for entry in entries:
        try:
            text = "\n".join(ln for ln in entry.read_text(errors="replace").splitlines() if not ln.lstrip().startswith("#"))
            if pattern.search(text):
                found.append(entry.name)
        except OSError:
            unreadable = True
    return found, unreadable


def allowed(argv: list) -> bool:
    """Exact read-only command templates; nothing else can run."""
    if not argv or not all(isinstance(a, str) for a in argv):
        return False
    if gateway_path_checks.read_allowed(argv, DOCKER):
        return True
    if argv[0] == "docker":
        if argv[:3] != DOCKER:
            return False
        rest = argv[3:]
        if len(rest) == 5 and rest[:4] == ["volume", "inspect", "-f", VOLUME_FORMAT]:
            return VOLUME_NAME.fullmatch(rest[4]) is not None
        if rest == ["ps", "-a", "--format", "{{.ID}} {{.Names}}"]:
            return True
        return len(rest) == 4 and rest[:2] == ["inspect", "-f"] and rest[2] in INSPECT_FORMATS and _ID.match(rest[3] or "") is not None
    if argv[0] == "nft":
        return len(argv) == 6 and argv[1:4] == ["-j", "list", "table"] and (argv[4], argv[5]) in NFT_TABLES
    if argv[0] == "nsenter":
        return (len(argv) == 10 and argv[1] == "-t" and re.fullmatch(r"[1-9][0-9]{1,6}", argv[2]) is not None and argv[3] == "-n"
                and argv[4:8] == ["nft", "-j", "list", "table"] and (argv[8], argv[9]) == NS_TABLE)
    return argv in (["atq"], ["systemctl", "list-unit-files", "--no-legend", "--no-pager"],
                    ["systemctl", "list-timers", "--all", "--no-legend", "--no-pager"], ["crontab", "-l"])


def run(argv: list):
    if not allowed(argv):
        raise PermissionError("command outside the audit's exact read-only templates")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=30, env=SAFE_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(argv, 124, "", "")           # the exception text is never carried


class Result:
    def __init__(self):
        self.lines, self.failed, self.results = [], False, {}

    def check(self, label: str, ok: bool, detail: str = "") -> bool:
        self.results[label] = ok
        self.lines.append(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" ({detail})" if detail else ""))
        self.failed = self.failed or not ok
        return ok

    def manual(self, text: str) -> None:
        self.lines.append(f"[MANUAL] not verified by this tool: {text}")


def _ok(r) -> bool:
    return r is not None and r.returncode == 0


_UNREADABLE = object()


def _json(r, error=None):
    try:
        return json.loads(r.stdout) if _ok(r) else error
    except ValueError:
        return error


def _inspect(runner, fmt: str, cid: str):
    return runner(DOCKER + ["inspect", "-f", fmt, cid])


def _containers(runner):
    r = runner(DOCKER + ["ps", "-a", "--format", "{{.ID}} {{.Names}}"])
    if not _ok(r):
        return None
    rows = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2 or not _ID.match(parts[0]):
            return None
        rows.append((parts[0], parts[1]))
    return rows


def _trusted_file(path: str, owner_uid: int, lstat=os.lstat) -> bool:
    """A regular file (never a symlink), owned by the expected user, not writable by group or others."""
    try:
        st = lstat(path)
    except OSError:
        return False
    return st.st_uid == owner_uid and statmod.S_ISREG(st.st_mode) and not st.st_mode & 0o022


def _trusted_dir(path: str, owner_uid: int, lstat=os.lstat) -> bool:
    try:
        st = lstat(path)
    except OSError:
        return False
    return st.st_uid == owner_uid and statmod.S_ISDIR(st.st_mode) and not st.st_mode & 0o022


def _bounded_trusted_bytes(path: str, owner_uid: int, lstat=os.lstat, *, limit=65536, private=False):
    """Read one stable, bounded regular-file snapshot without following a final symlink."""
    def trusted(st):
        return (statmod.S_ISREG(st.st_mode) and st.st_uid == owner_uid
                and not st.st_mode & 0o022 and st.st_size <= limit
                and (not private or st.st_mode & 0o7777 in (0o400, 0o600)))

    def stamp(st):
        return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_gid,
                st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    try:
        before = lstat(path)
        if not trusted(before):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            opened = os.fstat(fd)
            if not trusted(opened) or stamp(opened) != stamp(before):
                return None
            data = bytearray()
            while len(data) <= limit:
                chunk = os.read(fd, min(8192, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            after = os.fstat(fd)
            current = lstat(path)
            if (len(data) > limit or len(data) != opened.st_size
                    or not trusted(after) or not trusted(current)
                    or stamp(opened) != stamp(after) or stamp(after) != stamp(current)):
                return None
            return bytes(data)
        finally:
            os.close(fd)
    except (OSError, AttributeError):
        return None


def _cron_bytes(path: str, owner_uid: int, lstat=os.lstat):
    return _bounded_trusted_bytes(path, owner_uid, lstat)


def _at_spool_problem(dirs, lstat=os.lstat) -> str | None:
    """None when no `at` job can be queued (no spool directory, or empty ones), else a fixed reason."""
    for d in dirs:
        try:
            st = lstat(d)
        except FileNotFoundError:
            continue
        except OSError:
            return "atq unavailable and an at spool could not be examined"
        if not statmod.S_ISDIR(st.st_mode):
            return "atq unavailable and an at spool is not a directory"
        try:
            jobs = [n for n in os.listdir(d) if n != ".SEQ"]
        except OSError:
            return "atq unavailable and an at spool could not be read"
        if jobs:
            return "atq unavailable and an at spool holds job files"
    return None


def audit(runner=run, marker=MARKER, lstat=os.lstat, owner_uid: int = 0, cron_dirs=CRON_DIRS, crontab_file="/etc/crontab",
          boot_paths=BOOT_SCRIPT_PATHS, linger_dir=LINGER_DIR, context_dirs=DOCKER_CONTEXT_DIRS,
          docker_daemon_json=DOCKER_DAEMON_JSON, docker_unit_paths=DOCKER_UNIT_PATHS, management=None, management_approved=None,
          at_spool_dirs=AT_SPOOL_DIRS, management_cron=None) -> Result:
    """`management` (the management_exception module) and `management_approved` (the owner's reviewed rows) are both None unless the
    exact-identity exception is enabled, in which case a peer that can reach the host is accepted only when its full identity equals a
    reviewed row; every other peer is judged exactly as before."""
    res = Result()
    res.management = "none"
    accepted_peers, accepted_cron = {}, {}
    res.check("manual-start marker is a regular file (not a symlink), root-owned, not group/other writable",
              _trusted_file(marker, owner_uid, lstat))
    res.check("marker's parent directory is a real directory, root-owned, not group/other writable",
              _trusted_dir(os.path.dirname(marker) or "/", owner_uid, lstat))
    rows = _containers(runner)
    res.check("docker container list readable", rows is not None)
    gatewayish = []
    mount_reasons: dict = {}
    escape_reasons: dict = {}
    per_peer, live_risky, unreadable_peers = [], [], 0
    verified_app_binds = set()
    own = own_containers(runner, rows, owner_uid, lstat)
    for cid, name in rows or []:
        image = _inspect(runner, "{{.Config.Image}}", cid)
        labels = _json(_inspect(runner, "{{json .Config.Labels}}", cid))
        mounts = _json(_inspect(runner, "{{json .Mounts}}", cid))
        _, reason = _check_mounts(runner, mounts, strict=False)
        host_config = _json(_inspect(runner, "{{json .HostConfig}}", cid))
        escape = _escape_reason(host_config)
        full_id = None
        if cid in own:
            reason = None                              # its only host bind is the reviewed one; the rest was judged as for any other peer
        elif management is not None:
            risks = peer_risk.labels(host_config, mounts) if isinstance(mounts, list) else None
            if risks is None:
                unreadable_peers += 1
            elif risks or reason or escape:
                ident, image_id = _inspect(runner, "{{.Id}}", cid), _inspect(runner, "{{.Image}}", cid)
                row = management.identity(ident.stdout.strip() if _ok(ident) else "", name,
                                          (image_id.stdout.strip().removeprefix("sha256:") if _ok(image_id) else ""), host_config,
                                          _json(_inspect(runner, "{{json .Config}}", cid)), mounts)
                if row is None:
                    unreadable_peers += 1
                else:
                    live_risky.append(row)
                    full_id = row["id"]
                    if (reason == "dangerous_host_path" and escape is None
                            and reviewed_app_bind.eligible(name, host_config, mounts)):
                        verified_app_binds.add(full_id)
        per_peer.append((full_id, reason, escape))
        by_image = _ok(image) and GATEWAY_WORDS.search(image.stdout) is not None
        by_label = isinstance(labels, dict) and any(GATEWAY_WORDS.search(f"{k}={v}") for k, v in labels.items())
        if GATEWAY_WORDS.search(name) or by_image or by_label:
            gatewayish.append((cid, labels))
        res.check("container image and labels readable", _ok(image) and isinstance(labels, dict)) if not (_ok(image) and isinstance(labels, dict)) else None
    if own:
        res.manual(f"{len(own)} of our own container(s) hold only their reviewed read-only bind (Gateway password file, backend marker directory)")
    if management is not None:
        res.check("management approval document is valid", management_approved is not None)
        ok_ids, why = management.accepted(live_risky, management_approved, verified_app_binds=verified_app_binds)
        accepted_peers = {k: v for k, v in (management_approved or {}).items() if k in ok_ids}
        res.management = management.digest(accepted_peers)
        res.check("every host-reaching peer has exactly its reviewed identity and permitted role",
                  not why and not unreadable_peers, ", ".join(why) + (f"; {unreadable_peers} unreadable" if unreadable_peers else ""))
        if ok_ids:
            res.manual(f"{len(ok_ids)} peer(s) accepted by exact identity on the owner's recorded decision; their trustworthiness is not judged here")
    else:
        ok_ids = set()
    for full_id, reason, escape in per_peer:
        if full_id in ok_ids:
            continue                                   # accepted by exact identity: judged by the check above, not the generic ones
        if reason:
            mount_reasons[reason] = mount_reasons.get(reason, 0) + 1
        if escape:
            escape_reasons[escape] = escape_reasons.get(escape, 0) + 1
    detail = lambda d: ", ".join(f"{k}={v}" for k, v in sorted(d.items()))
    res.check("no container mounts the Docker socket, the host root, a system path or an opaque volume (a container that can reach the host can start the gateway)",
              not mount_reasons, detail(mount_reasons))
    res.check("no container can escape to the host (privileged, host pid or user namespace, escape capability)", not escape_reasons, detail(escape_reasons))
    api_reasons, api_unreadable = _docker_api_exposure(docker_daemon_json, docker_unit_paths)
    res.check("the Docker API is not exposed beyond the default local socket (daemon.json, docker unit and drop-ins)",
              not api_reasons and not api_unreadable, "; ".join(api_reasons) + ("; unreadable" if api_unreadable else ""))
    res.check("gateway-like containers (by name, image or label) found; none is also fine", True, f"{len(gatewayish)}")
    for index, (cid, labels) in enumerate(gatewayish, 1):
        policy = _json(_inspect(runner, "{{json .HostConfig.RestartPolicy}}", cid))
        res.check(f"container #{index} restart policy is exactly 'no'",
                  isinstance(policy, dict) and policy.get("Name") == "no" and not policy.get("MaximumRetryCount"))
        res.check(f"container #{index} is not owned by Coolify", isinstance(labels, dict) and not any(k.startswith("coolify") for k in labels))
    units = runner(["systemctl", "list-unit-files", "--no-legend", "--no-pager"])
    if _ok(units):
        enabled = [ln for ln in units.stdout.splitlines() if re.search(r"ops46|ibkr|gateway", ln, re.I) and re.search(r"\benabled", ln)]
        res.check("no ops46/ibkr/gateway systemd unit is enabled", not enabled, f"{len(enabled)} enabled")
    else:
        res.check("systemd unit list readable", False)
    cron = runner(["crontab", "-l"])
    if _ok(cron) or (cron is not None and cron.returncode == 1 and "no crontab" in (cron.stderr or "").lower()):
        lines = [ln for ln in (cron.stdout.splitlines() if _ok(cron) else []) if ln.strip() and not ln.lstrip().startswith("#")]
        res.check("no gateway/ibkr/@reboot entry in the invoking user's crontab", not [ln for ln in lines if re.search(r"gateway|ibkr|@reboot", ln, re.I)])
    else:
        res.check("crontab readable", False)
    timers = runner(["systemctl", "list-timers", "--all", "--no-legend", "--no-pager"])
    res.check("no gateway/ibkr systemd timer", _ok(timers) and not [ln for ln in timers.stdout.splitlines() if re.search(r"gateway|ibkr|ops46", ln, re.I)])
    for target in (crontab_file, *cron_dirs):
        path = Path(target)
        found, unreadable = [], False
        try:
            entries = [path] if path.is_file() else (sorted(path.iterdir()) if path.is_dir() else [])
        except OSError:
            entries, unreadable = [], True
        for entry in entries:
            try:
                if entry.is_file() and re.search(r"gateway|ibkr|@reboot", "\n".join(
                        ln for ln in entry.read_text(errors="replace").splitlines() if not ln.lstrip().startswith("#")), re.I):
                    data = _cron_bytes(str(entry), owner_uid, lstat) if management is not None and management_cron else None
                    if data is not None and management.cron_accepts(str(entry), data, management_cron):
                        accepted_cron[str(entry)] = management_cron[str(entry)]      # reviewed exactly (path and bytes) by the owner
                    else:
                        found.append(entry.name)
            except OSError:
                unreadable = True
        res.check(f"no gateway/ibkr/@reboot entry in {target}", not found and not unreadable, "unreadable" if unreadable else "")
    if management is not None and management_cron:
        res.check("every approved cron file is present with exactly the reviewed content", set(accepted_cron) == set(management_cron),
                  f"{len(set(management_cron) - set(accepted_cron))} not matched")
        if accepted_cron:
            res.manual(f"{len(accepted_cron)} cron file(s) with a boot entry accepted by exact content on the owner's recorded review; what they do is not judged here")
        res.management = management.digest(accepted_peers, {k: v for k, v in accepted_cron.items()})
    at = runner(["atq"])
    if _ok(at):
        res.check("no queued `at` job", not at.stdout.strip(), "atq non-empty" if at.stdout.strip() else "")
    else:
        # atq missing or failing. `at` not installed means no spool directory exists, hence no queued job; if a spool exists it must be
        # readable and hold no job file (only the sequence file `.SEQ`). Anything unreadable or non-empty refuses.
        problem = _at_spool_problem(at_spool_dirs, lstat)
        res.check("no queued `at` job", problem is None, problem or "")
    for target in boot_paths:
        found, unreadable = _scan_tree(Path(target))
        res.check(f"no gateway/ibkr/docker-start content in {target}", not found and not unreadable, "unreadable" if unreadable else "")
    res.check("no lingering systemd user (user units could start at boot)", _empty_dir(linger_dir))
    res.check("no second Docker context", all(_empty_dir(d) for d in context_dirs))
    for text in MANUAL_CHECKS:
        res.manual(text)
    return res


_START_WORDS = re.compile(r"gateway|ibkr|docker\s+(?:start|run|compose|restart)", re.I)


def _scan_tree(path: Path):
    """(files whose non-comment content names the gateway or a docker start, whether anything was unreadable). Symlinks are
    followed one level by name only: a *.wants link whose own name matches counts, and its target is read."""
    found, unreadable = [], False
    try:
        if not path.exists() and not path.is_symlink():
            return found, unreadable
        entries = [path] if path.is_file() else sorted(path.rglob("*"))
    except OSError:
        return found, True
    for entry in entries:
        try:
            if entry.is_symlink() and _START_WORDS.search(entry.name):
                found.append(entry.name)
                continue
            if entry.is_file():
                text = "\n".join(ln for ln in entry.read_text(errors="replace").splitlines() if not ln.lstrip().startswith("#"))
                if _START_WORDS.search(text):
                    found.append(entry.name)
        except OSError:
            unreadable = True
    return found, unreadable


def _empty_dir(path: str) -> bool:
    try:
        return not any(Path(path).iterdir())
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _read_text(path: str, owner_uid: int = 0, lstat=os.lstat) -> str | None:
    if not _trusted_file(path, owner_uid, lstat):
        return None
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _fingerprint_of(docs: list) -> str | None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ibkr_guard import fingerprint
    entries = []
    for doc in docs:
        if not (isinstance(doc, dict) and isinstance(doc.get("nftables"), list)):
            return None
        entries += [e for e in doc["nftables"] if "metainfo" not in e]
    if not entries:
        return None
    try:
        return fingerprint({"nftables": entries})
    except (ValueError, KeyError, TypeError):
        return None


def installed_policy_fingerprint(runner=run) -> str | None:
    """Digest of the installed HOST nft tables, using the guard's own normalisation (volatile handles and counters ignored)."""
    return _fingerprint_of([_json(runner(["nft", "-j", "list", "table", family, table])) for family, table in NFT_TABLES])


def namespace_policy_fingerprint(runner, holder_pid: str) -> str | None:
    """Digest of the table installed INSIDE the holder's network namespace."""
    if re.fullmatch(r"[1-9][0-9]{1,6}", holder_pid or "") is None:
        return None
    return _fingerprint_of([_json(runner(["nsenter", "-t", holder_pid, "-n", "nft", "-j", "list", "table", *NS_TABLE]))])


def compose_pin(path: Path = COMPOSE) -> str | None:
    m = re.search(r"^\s*image:\s*(\S+)\s*$", path.read_text(), re.M)
    return m.group(1) if m and _DIGEST_IMAGE.match(m.group(1)) else None


def _approved(text: str | None):
    """Parse `host=<sha256>` / `namespace=<sha256>` lines; anything else is no approval."""
    if not text:
        return None
    parsed = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if set(parsed) != {"host", "namespace"} or not all(re.fullmatch(r"[0-9a-f]{64}", v or "") for v in parsed.values()):
        return None
    return parsed


def command_digest(entrypoint, cmd) -> str:
    return hashlib.sha256(json.dumps([entrypoint, cmd], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


APPROVAL_LABEL = "root-owned start approval binds the policies, image digest, command and both effective configurations"


def approval_value(host: str, namespace: str, image_digest: str, cmd_digest: str, gateway_cfg: str, holder_cfg: str) -> str:
    return hashlib.sha256(f"{host}|{namespace}|{image_digest}|{cmd_digest}|{gateway_cfg}|{holder_cfg}".encode()).hexdigest()


def config_digest(host_config, config, mounts) -> str | None:
    """Digest of the whole effective container configuration: HostConfig, the parts of Config that define what runs and how it is
    wired, and the resolved mounts. Printed nowhere; compared with the digest the root-owned approval binds."""
    if not (isinstance(host_config, dict) and isinstance(config, dict) and isinstance(mounts, list)):
        return None
    if host_config.get("OomKillDisable") is False:      # on cgroup v2 Docker rewrites the default false to null when a container starts
        host_config = {**host_config, "OomKillDisable": None}
    for key in ("Dns", "DnsOptions", "DnsSearch"):     # a restarted Docker daemon reads an absent list back as an empty one
        if key in host_config and host_config[key] is None:
            host_config = {**host_config, key: []}
    keep = {k: config.get(k) for k in ("Image", "Env", "Entrypoint", "Cmd", "User", "ExposedPorts", "Volumes", "WorkingDir", "Healthcheck")}
    blob = json.dumps({"host": host_config, "config": keep, "mounts": mounts}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def _isolation_problems(host_config, mounts, allow_secret=False, owner_uid: int = 0, lstat=os.lstat) -> list[str]:
    """Reasons the effective configuration could defeat the isolation (empty when none found). Not a substitute for the digest."""
    if not isinstance(host_config, dict) or not isinstance(mounts, list):
        return ["configuration unreadable"]
    problems = []
    if host_config.get("PidMode") not in ("", None):
        problems.append("pid namespace is not private")
    if host_config.get("IpcMode") not in ("", None, "private", "shareable"):
        problems.append("ipc namespace is shared with another container or the host")
    if host_config.get("UsernsMode") not in ("", None):
        problems.append("user namespace mode set")
    options = host_config.get("SecurityOpt")
    if (not isinstance(options, list) or not all(isinstance(o, str) for o in options)
            or options not in
            (["no-new-privileges"], ["no-new-privileges:true"], ["no-new-privileges=true"])):
        problems.append("no-new-privileges is not set")
    if host_config.get("Devices"):
        problems.append("devices are attached")
    if host_config.get("Privileged") is not False:
        problems.append("privileged or unreadable")
    exempt = set()
    if allow_secret:
        ok = [m for m in mounts if isinstance(m, dict) and _secret_bind_ok(m, owner_uid, lstat)]
        if len(ok) == 1:
            exempt = {ok[0]["Source"]}
    def plain(bind):
        parts = str(bind).split(":")
        return len(parts) >= 2 and parts[0] in exempt and parts[1] == SECRET_DEST and len(parts) > 2 and "ro" in parts[2].split(",")
    sources = [str(m.get("Source", "")) for m in mounts if isinstance(m, dict) and m.get("Type") != "volume"
               and not (m.get("Source") in exempt and m.get("Destination") == SECRET_DEST)] + [
        str(b).split(":", 1)[0] for b in (host_config.get("Binds") or []) if not plain(b)]
    targets = [str(m.get("Destination", "")) for m in mounts if isinstance(m, dict)]
    if any(src.startswith("/") for src in sources):
        problems.append("a host path that exposes the system or the Docker socket is mounted")
    if any("docker.sock" in t for t in targets):
        problems.append("the Docker socket is mounted")
    return problems


def gate(runner=run, *, marker=MARKER, approved_policy=APPROVED_POLICY, start_approval=START_APPROVAL, compose=COMPOSE, lstat=os.lstat,
         owner_uid: int = 0, cron_dirs=CRON_DIRS, crontab_file="/etc/crontab", boot_paths=BOOT_SCRIPT_PATHS, linger_dir=LINGER_DIR,
         context_dirs=DOCKER_CONTEXT_DIRS, docker_daemon_json=DOCKER_DAEMON_JSON, docker_unit_paths=DOCKER_UNIT_PATHS,
         management=None, management_approved=None, management_cron=None, trading_capable=TRADING_CAPABLE,
         filter_baseline=gateway_path_checks.FILTER_BASELINE, filter_owned=gateway_path_checks.FILTER_OWNED,
         endpoint_binding=gateway_path_checks.ENDPOINT_BINDING, path_readlink=os.readlink, gateway_running=False) -> Result:
    # `gateway_running` changes only what the endpoint receipt check expects of the Gateway; "never started" below still fails then.
    res = Result()
    res.pinned = {}                                   # identities and digests this run verified, for drift detection
    audit_res = audit(runner, marker, lstat, owner_uid, cron_dirs, crontab_file, boot_paths, linger_dir, context_dirs,
                      docker_daemon_json, docker_unit_paths, management, management_approved, management_cron=management_cron)
    res.pinned["management"] = audit_res.management          # the accepted management set is part of the verified state ('none' when empty)
    res.check("startup-bypass audit passes", not audit_res.failed, f"{sum(1 for l in audit_res.lines if l.startswith('[FAIL]'))} failing")
    rows = _containers(runner) or []
    approved = _approved(_read_text(approved_policy, owner_uid, lstat))
    res.check("approved policy fingerprint file present (root-owned, host= and namespace= lines)", approved is not None)
    installed = installed_policy_fingerprint(runner)
    res.check("installed host nft policy readable", installed is not None)
    res.check("installed host policy fingerprint equals the approved one", bool(approved and installed and approved["host"] == installed))
    holder = [cid for cid, name in rows if name == HOLDER_NAME]
    res.check("exactly one idle namespace-holder container", len(holder) == 1)
    holder_id = holder_pid = None
    if len(holder) == 1:
        state = _inspect(runner, "{{.State.Running}} {{.State.Health.Status}}", holder[0])
        res.check("namespace holder running and healthy", _ok(state) and state.stdout.strip() == "true healthy")
        policy = _json(_inspect(runner, "{{json .HostConfig.RestartPolicy}}", holder[0]))
        res.check("namespace holder restart policy is exactly 'no'", isinstance(policy, dict) and policy.get("Name") == "no")
        ident, pid = _inspect(runner, "{{.Id}}", holder[0]), _inspect(runner, "{{.State.Pid}}", holder[0])
        holder_id = ident.stdout.strip() if _ok(ident) and _FULL_ID.fullmatch(ident.stdout.strip()) and ident.stdout.strip().startswith(holder[0]) else None
        holder_pid = pid.stdout.strip() if _ok(pid) else None
        res.check("holder identity and process id readable", holder_id is not None and re.fullmatch(r"[1-9][0-9]{1,6}", holder_pid or "") is not None)
        res.pinned.update(holder_id=holder_id, holder_pid=holder_pid)
    ns_installed = namespace_policy_fingerprint(runner, holder_pid) if holder_pid else None
    res.check("namespace-local nft policy readable inside the holder", ns_installed is not None)
    res.check("namespace-local policy fingerprint equals the approved one", bool(approved and ns_installed and approved["namespace"] == ns_installed))
    gw = [cid for cid, name in rows if name == GATEWAY_NAME]
    res.check("exactly one gateway container, created and not running", len(gw) == 1)
    pin = compose_pin(compose)
    res.check("Compose image is digest-pinned", pin is not None)
    cmd_digest = gateway_cfg = holder_cfg = None
    if len(holder) == 1:
        h = holder[0]
        hc, cf, mt = (_json(_inspect(runner, f, h), _UNREADABLE) for f in ("{{json .HostConfig}}", "{{json .Config}}", "{{json .Mounts}}"))
        holder_cfg = config_digest(hc, cf, _verified_mounts(runner, mt, strict=True))
        res.check("holder effective configuration readable", holder_cfg is not None)
        problems = _isolation_problems(hc, mt) if holder_cfg else ["configuration unreadable"]
        res.check("holder effective configuration cannot defeat the isolation", not problems, "; ".join(problems))
    if len(gw) == 1:
        g = gw[0]
        status = _inspect(runner, "{{.State.Status}}", g)
        res.check("gateway container is 'created' (never started)", _ok(status) and status.stdout.strip() == "created")
        image = _inspect(runner, "{{.Config.Image}}", g)
        res.check("gateway image equals the Compose digest pin", bool(_ok(image) and pin and image.stdout.strip() == pin))
        env = _json(_inspect(runner, "{{json .Config.Env}}", g))
        pairs = dict(e.split("=", 1) for e in env if isinstance(e, str) and "=" in e) if isinstance(env, list) else None
        # An order-accepting Gateway needs the owner's own file; the start approval binds the whole environment either way.
        capable = _trusted_file(trading_capable, owner_uid, lstat) is True
        wanted = dict(REQUIRED_ENV, READ_ONLY_API="no") if capable else REQUIRED_ENV
        res.check("gateway environment is paper, read-only, secondary-session, no blind trading",
                  pairs is not None and all(pairs.get(k) == v for k, v in wanted.items())
                  and pairs.get("OPS4_TRADING_CAPABLE", "no") == ("yes" if capable else "no"),
                  "the owner chose a trading-capable Gateway" if capable else "")
        net = _inspect(runner, "{{.HostConfig.NetworkMode}}", g)
        res.check("gateway joins exactly the holder's network namespace (container:<holder id>)",
                  bool(holder_id and _ok(net) and net.stdout.strip() == f"container:{holder_id}"))
        priv = _inspect(runner, "{{.HostConfig.Privileged}}", g)
        res.check("gateway is not privileged", _ok(priv) and priv.stdout.strip() == "false")
        cap_add = _json(_inspect(runner, "{{json .HostConfig.CapAdd}}", g), _UNREADABLE)
        res.check("gateway has no added capabilities", cap_add in (None, []))
        cap_drop = _json(_inspect(runner, "{{json .HostConfig.CapDrop}}", g))
        res.check("gateway drops NET_ADMIN and NET_RAW", isinstance(cap_drop, list) and {"NET_ADMIN", "NET_RAW"} <= {str(c).upper().removeprefix("CAP_") for c in cap_drop})   # Docker 29 stores CAP_NET_RAW
        ports = _json(_inspect(runner, "{{json .HostConfig.PortBindings}}", g), _UNREADABLE)
        res.check("gateway publishes no ports", ports in (None, {}))
        ep, cmd = _json(_inspect(runner, "{{json .Config.Entrypoint}}", g), _UNREADABLE), _json(_inspect(runner, "{{json .Config.Cmd}}", g), _UNREADABLE)
        valid = all(v is None or (isinstance(v, list) and all(isinstance(x, str) for x in v))
                    for v in (ep, cmd)) and bool(ep or cmd)
        res.check("entrypoint and command readable", valid)
        cmd_digest = command_digest(ep, cmd) if valid else None
        hc, cf, mt = (_json(_inspect(runner, f, g), _UNREADABLE) for f in ("{{json .HostConfig}}", "{{json .Config}}", "{{json .Mounts}}"))
        gateway_cfg = config_digest(hc, cf, _verified_mounts(runner, mt, strict=True, allow_secret=True, owner_uid=owner_uid, lstat=lstat))
        res.check("gateway effective configuration readable", gateway_cfg is not None)
        problems = _isolation_problems(hc, mt, True, owner_uid, lstat) if gateway_cfg else ["configuration unreadable"]
        res.check("gateway effective configuration cannot defeat the isolation", not problems, "; ".join(problems))
        ident = _inspect(runner, "{{.Id}}", g)
        full_id = ident.stdout.strip() if _ok(ident) else ""
        verified = bool(_FULL_ID.fullmatch(full_id) and full_id.startswith(g))
        res.check("full gateway identity matches the selected container", verified)
        res.pinned.update(gateway_id=full_id if verified else None)
    guards_verified = bool(approved and installed and approved["host"] == installed
                           and ns_installed and approved["namespace"] == ns_installed)
    path_results, path_digest = gateway_path_checks.check(
        runner, docker=DOCKER, trusted_bytes=_bounded_trusted_bytes, holder_id=holder_id,
        gateway_id=res.pinned.get("gateway_id"), host_fingerprint=installed, namespace_fingerprint=ns_installed,
        guards_verified=guards_verified, owner_uid=owner_uid, lstat=lstat, readlink=path_readlink,
        filter_baseline=filter_baseline, filter_owned=filter_owned, endpoint_binding=endpoint_binding, gateway_running=gateway_running)
    for label, passed, detail in path_results:
        res.check(label, passed, detail)
    res.pinned["path"] = path_digest
    approval = _read_text(start_approval, owner_uid, lstat)
    digest = pin.split("@", 1)[1] if pin else None
    expected = (approval_value(approved["host"], approved["namespace"], digest, cmd_digest, gateway_cfg, holder_cfg)
                if approved and digest and cmd_digest and gateway_cfg and holder_cfg else None)
    res.check(APPROVAL_LABEL, bool(expected and approval == expected))
    res.pinned["start_approval"] = expected                     # not printed; only ``gateway_start.py`` drafts it for the owner
    res.pinned.update(installed_host=installed, installed_namespace=ns_installed, gateway_cfg=gateway_cfg, holder_cfg=holder_cfg, command=cmd_digest)
    # Unconditional in this change (see the module docstring): the isolation design is not wired and no start is authorised.
    res.check(START_LABEL, False,
              "not implemented: this gate only reports; it never authorises")
    return res


def gate_stable(runner=run, **kw) -> Result:
    """Run the gate twice and refuse if any verified identity or digest differs between the runs (check/start drift): a later start
    tool must do this immediately before acting, on the ids this returns, never on names."""
    first, second = gate(runner, **kw), gate(runner, **kw)
    # Never discard transient failures just because the repeated read succeeded.
    for label, passed in first.results.items():
        if not passed and second.results.get(label) is not False:
            second.check("first pass failed: " + label, False)
    stable = bool(first.pinned) and first.pinned == second.pinned and all(first.pinned.values())
    second.check("identities and digests are identical across two consecutive runs", stable)
    return second


class GateBusy(Exception):
    pass


def locked(path: str = "/run/olbos-gateway-gate.lock"):
    """Exclusive, non-blocking lock so a second operator (or a second invocation) cannot run the gate concurrently."""
    import fcntl
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise GateBusy from None
    return fd


def management_kwargs() -> dict:
    """The exact-identity management exception, only when it is enabled (it ships disabled): the module and the owner's reviewed rows."""
    import management_exception
    if not management_exception.MANAGEMENT_EXCEPTION_ENABLED:
        return {}
    snapshot = management_exception.load_snapshot()
    peers, cron = snapshot if snapshot is not None else (None, None)
    return {"management": management_exception, "management_approved": peers, "management_cron": cron}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["audit", "gate"])
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root (it reads /etc/olbos and the Docker socket).", file=sys.stderr)
        return 2
    try:
        fd = locked()
    except (GateBusy, OSError):
        print("refused: another gateway gate or audit run holds the lock (or it cannot be taken).", file=sys.stderr)
        return 2
    try:
        res = audit(**management_kwargs()) if args.command == "audit" else gate_stable(**management_kwargs())
    finally:
        os.close(fd)
    print("\n".join(res.lines))
    if args.command == "audit":
        print("\nAUDIT " + ("FAILED" if res.failed else "AUTOMATED CHECKS PASSED — NOT AN ALL-CLEAR; the MANUAL lines above still need a person")
              + ". Read-only; nothing was changed or started.")
        return 1 if res.failed else 0
    print("\nGATE: REFUSED. This change never authorises a start and prints no start command. Nothing was changed or started.")
    return 1


if __name__ == "__main__":
    sys.exit(main())

