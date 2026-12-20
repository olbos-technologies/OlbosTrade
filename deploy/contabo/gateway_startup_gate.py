#!/usr/bin/env python3
"""G4 startup safeguards for the Contabo IBKR Gateway: a read-only bypass audit and a fail-closed manual-start gate.

OWNER DECISION D2: after any reboot the gateway stays DOWN until an operator starts it deliberately. "Nothing automatic can start
it" must be demonstrated, not assumed, so this module has two subcommands and neither starts anything.

  audit  Read-only. AUTOMATED checks of the startup-bypass inventory in MIGRATION_WORKPLAN_2026-12-19.md: the manual-start marker
         (lstat, root-owned, not group/other-writable, parent directory root-owned and not writable by others), no gateway container
         (identified by NAME, by IMAGE, or by being named in a Coolify label) with a restart policy other than exactly `no`, no
         Coolify-owned gateway, no enabled ops46/ibkr/gateway systemd unit, no gateway/ibkr cron or timer (the invoking user's
         crontab, /etc/crontab, /etc/cron.*, /var/spool/cron). Any command that fails, times out or prints something unexpected is a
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
         policy fingerprints, image digest and the entrypoint/command digest together.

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

MARKER = "/etc/olbos/gateway-manual-start"
APPROVED_POLICY = "/etc/olbos/gateway-policy.fingerprint"        # two lines: host=<sha256>, namespace=<sha256>; written by a reviewed step
START_APPROVAL = "/etc/olbos/gateway-start-approved"             # binds both fingerprints + image digest + command digest; absent in this change
SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
GATEWAY_NAME, HOLDER_NAME = "ibkr-gateway", "ibkr-namespace-holder"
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
    "{{json .Config.Cmd}}"})
CRON_DIRS = ("/etc/cron.d", "/etc/cron.hourly", "/etc/cron.daily", "/etc/cron.weekly", "/etc/cron.monthly",
             "/var/spool/cron", "/var/spool/cron/crontabs")
MANUAL_CHECKS = (
    "a renamed wrapper script, unit or container that does not contain 'gateway' or 'ibkr' in its name, image or content",
    "other deployment mechanisms (Coolify's own scheduler or redeploy hooks, any orchestrator, a second Docker context)",
    "scheduled jobs of other users that this process cannot read, and anything started from a login shell or profile",
    "that the host marker survives an operator mistake: its presence only blocks the repository's own scripts, not a manual docker start",
)


def allowed(argv: list) -> bool:
    """Exact read-only command templates; nothing else can run."""
    if not argv or not all(isinstance(a, str) for a in argv):
        return False
    if argv[0] == "docker":
        if argv[:3] != DOCKER:
            return False
        rest = argv[3:]
        if rest == ["ps", "-a", "--format", "{{.ID}} {{.Names}}"]:
            return True
        return len(rest) == 4 and rest[:2] == ["inspect", "-f"] and rest[2] in INSPECT_FORMATS and _ID.match(rest[3] or "") is not None
    if argv[0] == "nft":
        return len(argv) == 6 and argv[1:4] == ["-j", "list", "table"] and (argv[4], argv[5]) in NFT_TABLES
    if argv[0] == "nsenter":
        return (len(argv) == 10 and argv[1] == "-t" and re.fullmatch(r"[1-9][0-9]{1,6}", argv[2]) is not None and argv[3] == "-n"
                and argv[4:8] == ["nft", "-j", "list", "table"] and (argv[8], argv[9]) == NS_TABLE)
    return argv in (["systemctl", "list-unit-files", "--no-legend", "--no-pager"],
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


def audit(runner=run, marker=MARKER, lstat=os.lstat, owner_uid: int = 0, cron_dirs=CRON_DIRS, crontab_file="/etc/crontab") -> Result:
    res = Result()
    res.check("manual-start marker is a regular file (not a symlink), root-owned, not group/other writable",
              _trusted_file(marker, owner_uid, lstat))
    res.check("marker's parent directory is a real directory, root-owned, not group/other writable",
              _trusted_dir(os.path.dirname(marker) or "/", owner_uid, lstat))
    rows = _containers(runner)
    res.check("docker container list readable", rows is not None)
    gatewayish = []
    for cid, name in rows or []:
        image = _inspect(runner, "{{.Config.Image}}", cid)
        labels = _json(_inspect(runner, "{{json .Config.Labels}}", cid))
        by_image = _ok(image) and GATEWAY_WORDS.search(image.stdout) is not None
        by_label = isinstance(labels, dict) and any(GATEWAY_WORDS.search(f"{k}={v}") for k, v in labels.items())
        if GATEWAY_WORDS.search(name) or by_image or by_label:
            gatewayish.append((cid, labels))
        res.check("container image and labels readable", _ok(image) and isinstance(labels, dict)) if not (_ok(image) and isinstance(labels, dict)) else None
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
                    found.append(entry.name)
            except OSError:
                unreadable = True
        res.check(f"no gateway/ibkr/@reboot entry in {target}", not found and not unreadable, "unreadable" if unreadable else "")
    for text in MANUAL_CHECKS:
        res.manual(text)
    return res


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


def approval_value(host: str, namespace: str, image_digest: str, cmd_digest: str) -> str:
    return hashlib.sha256(f"{host}|{namespace}|{image_digest}|{cmd_digest}".encode()).hexdigest()


def gate(runner=run, *, marker=MARKER, approved_policy=APPROVED_POLICY, start_approval=START_APPROVAL, compose=COMPOSE, lstat=os.lstat,
         owner_uid: int = 0, cron_dirs=CRON_DIRS, crontab_file="/etc/crontab") -> Result:
    res = Result()
    audit_res = audit(runner, marker, lstat, owner_uid, cron_dirs, crontab_file)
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
        holder_id = ident.stdout.strip() if _ok(ident) and _FULL_ID.match(ident.stdout.strip()) else None
        holder_pid = pid.stdout.strip() if _ok(pid) else None
        res.check("holder identity and process id readable", holder_id is not None and re.fullmatch(r"[1-9][0-9]{1,6}", holder_pid or "") is not None)
    ns_installed = namespace_policy_fingerprint(runner, holder_pid) if holder_pid else None
    res.check("namespace-local nft policy readable inside the holder", ns_installed is not None)
    res.check("namespace-local policy fingerprint equals the approved one", bool(approved and ns_installed and approved["namespace"] == ns_installed))
    gw = [cid for cid, name in rows if name == GATEWAY_NAME]
    res.check("exactly one gateway container, created and not running", len(gw) == 1)
    pin = compose_pin(compose)
    res.check("Compose image is digest-pinned", pin is not None)
    cmd_digest = None
    if len(gw) == 1:
        g = gw[0]
        status = _inspect(runner, "{{.State.Status}}", g)
        res.check("gateway container is 'created' (never started)", _ok(status) and status.stdout.strip() == "created")
        image = _inspect(runner, "{{.Config.Image}}", g)
        res.check("gateway image equals the Compose digest pin", bool(_ok(image) and pin and image.stdout.strip() == pin))
        env = _json(_inspect(runner, "{{json .Config.Env}}", g))
        pairs = dict(e.split("=", 1) for e in env if isinstance(e, str) and "=" in e) if isinstance(env, list) else None
        res.check("gateway environment is paper, read-only, secondary-session, no blind trading",
                  pairs is not None and all(pairs.get(k) == v for k, v in REQUIRED_ENV.items()))
        net = _inspect(runner, "{{.HostConfig.NetworkMode}}", g)
        res.check("gateway joins exactly the holder's network namespace (container:<holder id>)",
                  bool(holder_id and _ok(net) and net.stdout.strip() == f"container:{holder_id}"))
        priv = _inspect(runner, "{{.HostConfig.Privileged}}", g)
        res.check("gateway is not privileged", _ok(priv) and priv.stdout.strip() == "false")
        cap_add = _json(_inspect(runner, "{{json .HostConfig.CapAdd}}", g), _UNREADABLE)
        res.check("gateway has no added capabilities", cap_add in (None, []))
        cap_drop = _json(_inspect(runner, "{{json .HostConfig.CapDrop}}", g))
        res.check("gateway drops NET_ADMIN and NET_RAW", isinstance(cap_drop, list) and {"NET_ADMIN", "NET_RAW"} <= {str(c).upper() for c in cap_drop})
        ports = _json(_inspect(runner, "{{json .HostConfig.PortBindings}}", g), _UNREADABLE)
        res.check("gateway publishes no ports", ports in (None, {}))
        ep, cmd = _json(_inspect(runner, "{{json .Config.Entrypoint}}", g), _UNREADABLE), _json(_inspect(runner, "{{json .Config.Cmd}}", g), _UNREADABLE)
        valid = all(v is None or (isinstance(v, list) and all(isinstance(x, str) for x in v))
                    for v in (ep, cmd)) and bool(ep or cmd)
        res.check("entrypoint and command readable", valid)
        cmd_digest = command_digest(ep, cmd) if valid else None
    approval = _read_text(start_approval, owner_uid, lstat)
    digest = pin.split("@", 1)[1] if pin else None
    expected = approval_value(approved["host"], approved["namespace"], digest, cmd_digest) if approved and digest and cmd_digest else None
    res.check("root-owned start approval binds the policies, image digest and command", bool(expected and approval == expected))
    # Unconditional in this change (see the module docstring): the isolation design is not wired and no start is authorised.
    res.check("a start is authorisable in this change (isolation design wired, owner activation approval)", False,
              "not implemented: this gate only reports; it never authorises")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["audit", "gate"])
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as root (it reads /etc/olbos and the Docker socket).", file=sys.stderr)
        return 2
    res = audit() if args.command == "audit" else gate()
    print("\n".join(res.lines))
    if args.command == "audit":
        print("\nAUDIT " + ("FAILED" if res.failed else "AUTOMATED CHECKS PASSED — NOT AN ALL-CLEAR; the MANUAL lines above still need a person")
              + ". Read-only; nothing was changed or started.")
        return 1 if res.failed else 0
    print("\nGATE: REFUSED. This change never authorises a start and prints no start command. Nothing was changed or started.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
