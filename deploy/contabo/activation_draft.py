"""Write a DRAFT of an owner activation file. Installing it (``ln -T``) is the owner's approval and is never done here."""
from __future__ import annotations

import os

import gateway_start as gs
import gateway_startup_gate as gate


def _exclusive(path, text, *, official_file, owner_uid, lstat) -> None:
    directory, name = os.path.split(os.path.realpath(path))
    official = os.path.dirname(os.path.realpath(official_file))
    if directory == official or directory.startswith(official + os.sep) or name == os.path.basename(official_file):
        raise ValueError("this tool never writes the file it drafts")
    if not gate._trusted_dir(directory, owner_uid, lstat):
        raise ValueError("draft directory must be owned by root and closed to group and others")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)


def write(path, digest_for_expiry, minutes, *, official_file, owner_uid, lstat, clock) -> int:
    """Exclusively create ``activate=<digest>`` / ``expires=<epoch>`` at ``path``, mode 0400. Returns the expiry.

    ``digest_for_expiry(expires)`` is the tool's own activation digest. Refuses the official file's directory, its name, a
    directory others can write to, an existing file, and a validity outside 1 to 60 minutes.
    """
    if type(minutes) is not int or not 1 <= minutes <= gs.MAX_VALIDITY_SECONDS // 60:
        raise ValueError("validity must be between 1 and 60 minutes")
    expires = int(clock()) + minutes * 60
    _exclusive(path, f"activate={digest_for_expiry(expires)}\nexpires={expires}\n", official_file=official_file,
               owner_uid=owner_uid, lstat=lstat)
    return expires


def write_value(path, value, *, official_file, owner_uid, lstat) -> None:
    """Exclusively create a one-line approval draft (the start approval), under the same refusals."""
    _exclusive(path, value + "\n", official_file=official_file, owner_uid=owner_uid, lstat=lstat)
