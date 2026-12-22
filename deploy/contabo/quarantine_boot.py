#!/usr/bin/env python3
"""Install ONLY the quarantine at boot, before Docker can start anything (shipped DISABLED).

Run by ``olbos-quarantine.service``. It loads the two drop-only tables, reads them back by fingerprint and exits. It adds no
permit, removes nothing, starts nothing and never calls Docker: it is ordered before Docker, and a ``docker`` command could
socket-activate the daemon that is waiting for this unit. Unattended, so there is no ``--confirm``: the tables can only add
protection, and what is loaded is the reviewed renderer's output checked against its own scratch fingerprint.

Exit 0 means the exact tables are present. Anything else means treat both bridges as unprotected.

DISABLED IN THIS REVISION: ``BOOT_QUARANTINE_ENABLED`` is False. Enabling it, and installing or enabling the unit on a host,
each need the owner's separate approval.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # the unit runs ``python3 -I``, which omits this
import gateway_startup_gate as gate
import ibkr_pre_attach_quarantine as q
import quarantine_apply as qa

BOOT_QUARANTINE_ENABLED = False   # reviewed change + the owner's separate approval required to flip; asserted by tests
EXIT_PRESENT, EXIT_UNVERIFIED, EXIT_DISABLED = 0, 1, 3


def boot(read=qa.run, *, enabled=None, run_dir=None, say=print) -> int:
    enabled = BOOT_QUARANTINE_ENABLED if enabled is None else enabled
    if not enabled:
        say("disabled: BOOT_QUARANTINE_ENABLED is False; nothing was changed")
        return EXIT_DISABLED
    try:
        run_dir = qa.RUN_DIR if run_dir is None else run_dir
        qa._prepare_dir(run_dir)
        path = qa._write(run_dir, "quarantine.nft", q.render())
        want = qa.expected_fingerprint(read, path)
        if want is None:
            say("UNVERIFIED: the expected fingerprint could not be computed; nothing was loaded")
            return EXIT_UNVERIFIED
        if qa.state(read, want) == "present":
            say("quarantine already present")
            return EXIT_PRESENT
        for _attempt in (1, 2):                                   # load again once; never delete
            result = read(["nft", "-f", path])
            if result.returncode == 0 and qa.state(read, want) == "present":
                say("quarantine installed and verified")
                return EXIT_PRESENT
        say("UNVERIFIED: the quarantine could not be confirmed; treat both bridges as unprotected")
        return EXIT_UNVERIFIED
    except Exception as exc:                                      # noqa: BLE001 - an error is never success
        say(f"UNVERIFIED: {type(exc).__name__}; treat both bridges as unprotected")
        return EXIT_UNVERIFIED


def main() -> int:
    if os.geteuid() != 0:
        print("refused: run as root.", file=sys.stderr)
        return EXIT_UNVERIFIED
    try:
        fd = gate.locked()
    except (gate.GateBusy, OSError):
        print("UNVERIFIED: another gateway run holds the lock", file=sys.stderr)
        return EXIT_UNVERIFIED
    try:
        return boot()
    finally:
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
