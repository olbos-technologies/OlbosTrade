"""Create a NEW, offline-seeded Gateway settings volume (Option A in G2_ALLOWLIST_OPTIONS.md).

Evidence: two offline captures (workflow runs 50675553199 and 50676281737) show that a fresh settings volume makes the vendor ask for
``ndc1.ibllc.com`` (not the reviewed ``cdc1.ibllc.com``), and that a settings file seeded with ``Peer=cdc1.ibllc.com:4001`` and
``Region=usr`` makes it ask for ``cdc1`` instead. This tool puts exactly those two non-secret lines into a brand-new volume, the same way the
capture lab did, so the Gateway's first start goes to the primary host. It is a deployment preparation step, not a start:

* the volume must NOT exist yet (a settings volume is never reused or overwritten: the runbook requires a new volume with each image);
* the only containers it runs use the pinned image with the vendor entrypoint replaced by ``/bin/sh``, ``--network none``, all capabilities
  dropped, ``no-new-privileges``, a read-only root filesystem, no environment and no secret; they write or read one file and exit;
* the pinned image must already be present (``--pull never``: nothing is downloaded);
* it never starts the Gateway or the holder, never removes or changes anything that exists, and never reads the rest of the settings file;
* the dry run (default) only checks the volume and the image; ``--execute --confirm <volume name>`` is the owner's explicit act;
* afterwards the file's Peer/Region lines are read back and must equal exactly the two seeded lines.

The volume name is then the one the Gateway compose file mounts (``gateway_settings``, external). The gate does not pin the file's content
(the vendor rewrites it): the readback here is evidence for the rehearsal, and a changed server is visible in the capture comparison.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

import ibkr_vendor_dns_lab as lab

IMAGE = lab.IMAGE
SECTIONS = lab.SEED_SECTIONS
DEFAULT_SECTION = "Communication"             # the section the evidence runs used; confirm against the Hetzner file with the read-only awk in G3_DNS_CAPTURE.md
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
VOLUME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,62}")
SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
RUN_FLAGS = ["--rm", "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--read-only", "--entrypoint", "/bin/sh"]
EXPECTED_READBACK = sorted([f"Peer={lab.SEED_PEER}", f"Region={lab.SEED_REGION}"])


def _run_argv(volume: str, section: str, readback: bool) -> list[str]:
    script = lab.READBACK_SCRIPT if readback else lab.SEED_SCRIPT
    args = ["sh", lab.JTS_INI] if readback else ["sh", lab.JTS_DIR, lab.JTS_INI, section, lab.SEED_PEER, lab.SEED_REGION]
    return DOCKER + ["run", *RUN_FLAGS, "-v", f"{volume}:{lab.JTS_DIR}", IMAGE, "-c", script, *args]


def allowed(argv, volume: str, section: str) -> bool:
    """Exactly the five command shapes this tool may run, for this volume and section; nothing else."""
    return argv in (DOCKER + ["volume", "inspect", volume], DOCKER + ["image", "inspect", IMAGE], DOCKER + ["volume", "create", volume],
                    _run_argv(volume, section, False), _run_argv(volume, section, True))


def run(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=120, env=SAFE_ENV)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(argv, 124, "", "")


def seed(volume: str, section: str = DEFAULT_SECTION, *, execute: bool = False, confirm: str = "", runner=None) -> tuple[str, list[str]]:
    """(status, lines). Statuses: refused, dry_run_ok, seeded_verified, seed_failed, readback_mismatch. Never raises."""
    lines: list[str] = []
    runner = runner or run

    def do(argv):
        if not allowed(argv, volume, section):
            raise PermissionError("command outside the exact templates")
        return runner(argv)

    try:
        if not VOLUME.fullmatch(volume or "") or section not in SECTIONS:
            return "refused", ["refused: volume name or section is not acceptable"]
        exists = do(DOCKER + ["volume", "inspect", volume])
        if exists is not None and exists.returncode == 0:
            return "refused", ["refused: the volume exists; a settings volume is never reused or overwritten"]
        if exists is None or exists.returncode != 1 or "no such volume" not in (exists.stderr or "").lower():
            return "refused", ["refused: could not establish that the volume is absent"]
        image = do(DOCKER + ["image", "inspect", IMAGE])
        if image is None or image.returncode != 0:
            return "refused", ["refused: the pinned image is not present locally (nothing is pulled)"]
        lines.append(f"checked: volume '{volume}' is absent and the pinned image is present")
        if not execute:
            return "dry_run_ok", lines + [f"would create the volume and write [{section}] Peer={lab.SEED_PEER} Region={lab.SEED_REGION} into a new settings file",
                                          f"to apply: --execute --confirm {volume}"]
        if confirm != volume:
            return "refused", lines + ["refused: --confirm must equal the volume name"]
        created = do(DOCKER + ["volume", "create", volume])
        if created.returncode != 0:
            return "seed_failed", lines + ["volume could not be created; nothing was written"]
        wrote = do(_run_argv(volume, section, False))
        if wrote.returncode != 0:
            return "seed_failed", lines + ["the volume was created but the settings file could not be written; inspect it by hand, nothing was removed"]
        back = do(_run_argv(volume, section, True))
        got = sorted(ln for ln in back.stdout.splitlines() if ln) if back.returncode == 0 else None
        if got != EXPECTED_READBACK:
            return "readback_mismatch", lines + ["the settings file's Peer/Region lines are not exactly the two seeded lines; do not start the Gateway on this volume"]
        return "seeded_verified", lines + [f"volume '{volume}' holds a new settings file with exactly Peer={lab.SEED_PEER} and Region={lab.SEED_REGION}",
                                           "nothing was started; the Gateway startup lock and every owner approval are unchanged"]
    except Exception:                                           # noqa: BLE001 - never leak raw output or exception text
        return "seed_failed", lines + ["an unexpected error stopped the step; nothing further was run"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--volume", required=True, help="NEW volume name the Gateway compose file mounts as gateway_settings")
    ap.add_argument("--section", default=DEFAULT_SECTION, choices=SECTIONS)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--confirm", default="")
    args = ap.parse_args(argv)
    status, lines = seed(args.volume, args.section, execute=args.execute, confirm=args.confirm)
    print("\n".join(lines))
    print(f"RESULT: {status}")
    return 0 if status in ("dry_run_ok", "seeded_verified") else 1


if __name__ == "__main__":
    sys.exit(main())
