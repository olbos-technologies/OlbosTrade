"""Read-only check of the seeded Gateway settings before an authorised start (Option A, G2_ALLOWLIST_OPTIONS.md).

The vendor may rewrite its settings file, so the seed written by ``gateway_settings_seed.py`` has to be re-read before every authorised
start. This tool changes nothing:

* the volume is mounted READ-ONLY (``:ro``) into one throwaway container of the pinned image with the vendor entrypoint replaced by
  ``/bin/sh``, ``--network none``, all capabilities dropped, ``no-new-privileges``, a read-only root filesystem, no environment and no
  secret; the pinned image must already be present (``--pull never``);
* the volume must exist and be a plain ``local`` volume with no driver options (an option such as a bind ``device=`` could point the
  "settings" at an arbitrary host path);
* only the ``Peer=`` and ``Region=`` lines are read, each with the section header it sits under, and only after stripping carriage
  returns (the file may have been written with CRLF). Nothing else in the file is printed;
* it passes only when those lines are exactly ``[<section>] Peer=cdc1.ibllc.com:4001`` and ``[<section>] Region=usr``: one of each, under the
  expected section, and no other Peer/Region line anywhere (a second one in another section is a mismatch, not ignored);
* the five outcomes are ``verified`` (the only exit 0), ``mismatch``, ``volume_not_acceptable``, ``refused`` and ``unreadable``.

A pass says the settings file names the reviewed primary server at this moment. It is not a login, does not widen any allowlist and is not
an approval to start; the start tool and the owner's activation are separate.
"""
from __future__ import annotations

import argparse
import sys

import gateway_settings_seed as seed

DOCKER, IMAGE, VOLUME, run = seed.DOCKER, seed.IMAGE, seed.VOLUME, seed.run
JTS_DIR, JTS_INI = seed.lab.JTS_DIR, seed.lab.JTS_INI
SECTIONS, DEFAULT_SECTION = seed.SECTIONS, seed.DEFAULT_SECTION
# Prints "[Section] Peer=..." / "[Section] Region=..." only; CRs removed first. Anything else in the file is never printed.
SCRIPT = ('tr -d "\\r" < "$1" 2>/dev/null | awk \'/^\\[/{s=$0} /^(Peer|Region)=/{print s" "$0}\' || true')
RUN_FLAGS = ["--rm", "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
             "--read-only", "--entrypoint", "/bin/sh"]
INSPECT_FORMAT = "{{.Driver}} {{json .Options}}"


def _read_argv(volume: str) -> list[str]:
    return DOCKER + ["run", *RUN_FLAGS, "-v", f"{volume}:{JTS_DIR}:ro", IMAGE, "-c", SCRIPT, "sh", JTS_INI]


def allowed(argv, volume: str) -> bool:
    """Exactly the four command shapes this tool may run, for this volume; nothing else."""
    return argv in (DOCKER + ["volume", "inspect", "--format", INSPECT_FORMAT, volume], DOCKER + ["image", "inspect", IMAGE], _read_argv(volume))


def expected_lines(section: str) -> list[str]:
    return sorted([f"[{section}] Peer={seed.lab.SEED_PEER}", f"[{section}] Region={seed.lab.SEED_REGION}"])


def check(volume: str, section: str = DEFAULT_SECTION, *, runner=None) -> tuple[str, list[str]]:
    """(status, lines). Never raises, never prints raw container output."""
    runner = runner or run

    def do(argv):
        if not allowed(argv, volume):
            raise PermissionError("command outside the exact templates")
        return runner(argv)

    try:
        if not VOLUME.fullmatch(volume or "") or section not in SECTIONS:
            return "refused", ["refused: volume name or section is not acceptable"]
        info = do(DOCKER + ["volume", "inspect", "--format", INSPECT_FORMAT, volume])
        if info is None or info.returncode != 0:
            return "unreadable", ["could not read the volume (missing, or docker unavailable)"]
        if info.stdout.strip() != "local null":
            return "volume_not_acceptable", ["the volume is not a plain local volume without driver options"]
        image = do(DOCKER + ["image", "inspect", IMAGE])
        if image is None or image.returncode != 0:
            return "refused", ["refused: the pinned image is not present locally (nothing is pulled)"]
        out = do(_read_argv(volume))
        if out is None or out.returncode != 0:
            return "unreadable", ["could not read the settings file"]
        got = sorted(line for line in out.stdout.splitlines() if line.strip())
        if got != expected_lines(section):
            return "mismatch", [f"the Peer/Region lines are not exactly the two seeded lines under [{section}]; found {len(got)} line(s); do not start the Gateway on this volume"]
        return "verified", [f"volume '{volume}': exactly [{section}] Peer={seed.lab.SEED_PEER} and Region={seed.lab.SEED_REGION}, nothing else of that kind",
                            "read-only; nothing was changed or started; this is not an approval to start"]
    except Exception:                                           # noqa: BLE001 - never leak raw output or exception text
        return "unreadable", ["an unexpected error stopped the check; nothing further was run"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--volume", required=True)
    ap.add_argument("--section", default=DEFAULT_SECTION, choices=SECTIONS)
    args = ap.parse_args(argv)
    status, lines = check(args.volume, args.section)
    print("\n".join(lines))
    print(f"RESULT: {status}")
    return 0 if status == "verified" else 1


if __name__ == "__main__":
    sys.exit(main())
