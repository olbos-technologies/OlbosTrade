#!/usr/bin/env python3
"""G4 startup safeguards for the Contabo IBKR Gateway: a read-only bypass audit and a fail-closed manual-start gate.

OWNER DECISION D2: after any reboot the gateway stays DOWN until an operator starts it deliberately. "Nothing automatic can start
it" must be demonstrated, not assumed, so this module has two subcommands and neither starts anything by itself in this change.

  audit  Read-only. Checks every row of the startup-bypass inventory in MIGRATION_WORKPLAN_2026-12-19.md that can be checked on the
         host: the manual-start marker, no gateway container with a restart policy other than `no`, no enabled ops46 systemd unit, no
         gateway/ibkr cron or timer, no gateway container owned by Coolify. Any command that fails, times out or prints something
         unexpected is a FAIL, never a pass. A container that does not exist is a pass (nothing can restart it).

  gate   The single place a vendor start may ever be authorised. It refuses unless EVERY precondition holds: the audit passes; the
         installed nft policy fingerprint equals the approved fingerprint file; the idle namespace-holder container is running and
         healthy with restart policy `no`; the gateway container (created, never started) has restart policy `no`, a
         digest-pinned image equal to the Compose pin, and the paper/read-only/secondary session environment; and a root-owned
         approval file binds the exact policy fingerprint AND image digest. No approval file exists in this change, so `gate` can
         only ever answer REFUSED here; it prints the one start command it would permit and never runs it (`--execute` is not
         implemented: starting the vendor process is an activation step that needs the owner's separate approval and a reviewed
         change). Policy drift, a missing holder or any mismatch is a refusal, exercised by tests.

Every command is matched against exact argv templates before it runs (no free-form flags, no shell), with a fixed environment.
Output contains only fixed labels and booleans: no container ids, environment values, secrets or raw command output.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

MARKER = "/etc/olbos/gateway-manual-start"
APPROVED_POLICY = "/etc/olbos/gateway-policy.fingerprint"        # written by a reviewed install step, not by this module
START_APPROVAL = "/etc/olbos/gateway-start-approved"             # binds policy fingerprint + image digest; absent in this change
SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
GATEWAY_NAME, HOLDER_NAME = "ibkr-gateway", "ibkr-namespace-holder"
NFT_TABLES = (("inet", "olbos_ibkr_guard"), ("bridge", "olbos_ibkr_l2"))
COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.coolify.ibkr.yml"
_ID = re.compile(r"^[0-9a-f]{12,64}$")
_DIGEST_IMAGE = re.compile(r"^[a-z0-9./_-]+@sha256:[0-9a-f]{64}$")
REQUIRED_ENV = {"TRADING_MODE": "paper", "DUAL_MODE": "no", "GATEWAY_OR_TWS": "gateway", "READ_ONLY_API": "yes",
                "EXISTING_SESSION_DETECTED_ACTION": "secondary", "TWOFA_TIMEOUT_ACTION": "exit", "RELOGIN_AFTER_TWOFA_TIMEOUT": "no",
                "ALLOW_BLIND_TRADING": "no", "CUSTOM_CONFIG": "no"}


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
        if len(rest) == 4 and rest[:2] == ["inspect", "-f"] and _ID.match(rest[3] or ""):
            return rest[2] in (
                "{{json .HostConfig.RestartPolicy}}", "{{json .Config.Labels}}", "{{.State.Running}} {{.State.Health.Status}}",
                "{{.Config.Image}}", "{{json .Config.Env}}", "{{.State.Status}}")
        return False
    if argv[0] == "nft":
        return len(argv) == 6 and argv[1:3] == ["-j", "list"] and argv[3] == "table" and (argv[4], argv[5]) in NFT_TABLES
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


def _ok(r) -> bool:
    return r is not None and r.returncode == 0


def _json(r):
    try:
        return json.loads(r.stdout) if _ok(r) else None
    except ValueError:
        return None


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


def _is_gatewayish(name: str) -> bool:
    return bool(re.search(r"gateway|ibkr", name, re.I))


def audit(runner=run, marker=MARKER, stat=os.stat, owner_uid: int = 0) -> Result:
    res = Result()
    # 1. the manual-start marker exists, is a regular file owned by root and not writable by others
    try:
        st = stat(marker)
        res.check("manual-start marker present, root-owned, not group/other writable",
                  st.st_uid == owner_uid and (st.st_mode & 0o170000) == 0o100000 and not st.st_mode & 0o022)
    except OSError:
        res.check("manual-start marker present, root-owned, not group/other writable", False, "cannot inspect")
    # 2/3. containers: every gateway-like one has restart policy `no` and is not Coolify-managed
    rows = _containers(runner)
    if rows is None:
        res.check("docker container list readable", False)
        rows = []
    else:
        res.check("docker container list readable", True)
    gatewayish = [(cid, name) for cid, name in rows if _is_gatewayish(name)]
    res.check("gateway-like containers found (none is also fine)", True, f"{len(gatewayish)}")
    for index, (cid, _name) in enumerate(gatewayish, 1):
        policy = _json(runner(DOCKER + ["inspect", "-f", "{{json .HostConfig.RestartPolicy}}", cid]))
        res.check(f"container #{index} restart policy is exactly 'no'",
                  isinstance(policy, dict) and policy.get("Name") == "no" and not policy.get("MaximumRetryCount"))
        labels = _json(runner(DOCKER + ["inspect", "-f", "{{json .Config.Labels}}", cid]))
        managed = isinstance(labels, dict) and any(k.startswith("coolify") for k in labels)
        res.check(f"container #{index} is not owned by Coolify", isinstance(labels, dict) and not managed)
    # 4. no ops46 systemd unit enabled
    units = runner(["systemctl", "list-unit-files", "--no-legend", "--no-pager"])
    if _ok(units):
        enabled = [ln for ln in units.stdout.splitlines() if re.search(r"ops46|ibkr|gateway", ln, re.I) and re.search(r"\benabled", ln)]
        res.check("no ops46/ibkr/gateway systemd unit is enabled", not enabled, f"{len(enabled)} enabled")
    else:
        res.check("systemd unit list readable", False)
    # 5. no cron or timer entry for the gateway
    cron = runner(["crontab", "-l"])
    cron_lines = [ln for ln in (cron.stdout.splitlines() if _ok(cron) else []) if ln.strip() and not ln.lstrip().startswith("#")]
    if _ok(cron) or (cron is not None and cron.returncode == 1 and "no crontab" in (cron.stderr or "").lower()):
        res.check("no gateway/ibkr crontab entry", not [ln for ln in cron_lines if re.search(r"gateway|ibkr|@reboot", ln, re.I)])
    else:
        res.check("crontab readable", False)
    timers = runner(["systemctl", "list-timers", "--all", "--no-legend", "--no-pager"])
    res.check("no gateway/ibkr systemd timer",
              _ok(timers) and not [ln for ln in timers.stdout.splitlines() if re.search(r"gateway|ibkr|ops46", ln, re.I)])
    for directory in ("/etc/cron.d", "/etc/cron.hourly", "/etc/cron.daily", "/etc/cron.weekly", "/etc/cron.monthly"):
        found = []
        try:
            for path in Path(directory).iterdir():
                try:
                    if path.is_file() and re.search(r"gateway|ibkr", path.read_text(errors="replace"), re.I):
                        found.append(path.name)
                except OSError:
                    found.append("unreadable")
        except FileNotFoundError:
            continue
        except OSError:
            found.append("unreadable")
        res.check(f"no gateway/ibkr entry in {directory}", not found)
    return res


def _read_text(path: str, owner_uid: int = 0) -> str | None:
    try:
        st = os.lstat(path)                      # lstat: a symlink is never trusted, whatever it points at
        if st.st_uid != owner_uid or st.st_mode & 0o022 or not (st.st_mode & 0o170000) == 0o100000:
            return None
        return Path(path).read_text().strip()
    except OSError:
        return None


def installed_policy_fingerprint(runner=run) -> str | None:
    """Digest of the installed nft tables, reusing the guard's own normalisation (volatile handles and counters ignored)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ibkr_guard import fingerprint
    entries = []
    for family, table in NFT_TABLES:
        r = runner(["nft", "-j", "list", "table", family, table])
        doc = _json(r)
        if not (isinstance(doc, dict) and isinstance(doc.get("nftables"), list)):
            return None
        entries += [e for e in doc["nftables"] if "metainfo" not in e]
    if not entries:
        return None
    try:
        return fingerprint({"nftables": entries})
    except (ValueError, KeyError, TypeError):
        return None


def compose_pin(path: Path = COMPOSE) -> str | None:
    m = re.search(r"^\s*image:\s*(\S+)\s*$", path.read_text(), re.M)
    return m.group(1) if m and _DIGEST_IMAGE.match(m.group(1)) else None


def gate(runner=run, *, marker=MARKER, approved_policy=APPROVED_POLICY, start_approval=START_APPROVAL, compose=COMPOSE, stat=os.stat,
         owner_uid: int = 0) -> Result:
    res = Result()
    audit_res = audit(runner, marker, stat, owner_uid)
    res.check("startup-bypass audit passes", not audit_res.failed, f"{sum(1 for l in audit_res.lines if l.startswith('[FAIL]'))} failing")
    rows = _containers(runner) or []
    # policy: installed fingerprint equals the approved one (a missing or altered policy refuses)
    approved = _read_text(approved_policy, owner_uid)
    installed = installed_policy_fingerprint(runner)
    res.check("approved policy fingerprint file present (root-owned)", approved is not None and re.fullmatch(r"[0-9a-f]{64}", approved or "") is not None)
    res.check("installed nft policy readable", installed is not None)
    res.check("installed policy fingerprint equals the approved fingerprint", bool(approved and installed and approved == installed))
    # namespace holder: running, healthy, restart policy no
    holder = [cid for cid, name in rows if name == HOLDER_NAME]
    res.check("exactly one idle namespace-holder container", len(holder) == 1)
    if len(holder) == 1:
        state = runner(DOCKER + ["inspect", "-f", "{{.State.Running}} {{.State.Health.Status}}", holder[0]])
        res.check("namespace holder running and healthy", _ok(state) and state.stdout.strip() == "true healthy")
        policy = _json(runner(DOCKER + ["inspect", "-f", "{{json .HostConfig.RestartPolicy}}", holder[0]]))
        res.check("namespace holder restart policy is exactly 'no'", isinstance(policy, dict) and policy.get("Name") == "no")
    # gateway container: created and NOT running, restart no, digest-pinned image equal to the Compose pin, locked-down env
    gw = [cid for cid, name in rows if name == GATEWAY_NAME]
    res.check("exactly one gateway container, created and not running", len(gw) == 1)
    pin = compose_pin(compose)
    res.check("Compose image is digest-pinned", pin is not None)
    if len(gw) == 1:
        status = runner(DOCKER + ["inspect", "-f", "{{.State.Status}}", gw[0]])
        res.check("gateway container is 'created' (never started)", _ok(status) and status.stdout.strip() == "created")
        image = runner(DOCKER + ["inspect", "-f", "{{.Config.Image}}", gw[0]])
        res.check("gateway image equals the Compose digest pin", bool(_ok(image) and pin and image.stdout.strip() == pin))
        env = _json(runner(DOCKER + ["inspect", "-f", "{{json .Config.Env}}", gw[0]]))
        pairs = dict(e.split("=", 1) for e in env if isinstance(e, str) and "=" in e) if isinstance(env, list) else None
        res.check("gateway environment is paper, read-only, secondary-session, no blind trading",
                  pairs is not None and all(pairs.get(k) == v for k, v in REQUIRED_ENV.items()))
    # the approval binds the exact policy fingerprint AND image digest; it does not exist in this change
    approval = _read_text(start_approval, owner_uid)
    digest = pin.split("@", 1)[1] if pin else None
    expected = hashlib.sha256(f"{approved}|{digest}".encode()).hexdigest() if approved and digest else None
    res.check("root-owned start approval binds this exact policy and image", bool(expected and approval == expected))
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
        print("\nAUDIT " + ("FAILED" if res.failed else "PASSED") + " — read-only; nothing was changed or started.")
        return 1 if res.failed else 0
    if res.failed:
        print("\nGATE: REFUSED — the gateway may not be started. Nothing was changed or started.")
        return 1
    print("\nGATE: all preconditions hold. The only permitted start command would be:\n  docker start " + GATEWAY_NAME
          + "\n(not executed: starting the vendor process needs the owner's separate approval and a reviewed change.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
