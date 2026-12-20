"""OPS-4: strictly read the fresh seed on the stopped, selected Gateway's actual local volume.

No Docker action, new container, secret output or settings write. The first-start
tool calls this twice before acting; the vendor may later rewrite the file.
Only the exact three-line Communication seed is accepted, not a previously
used or arbitrary settings file. Trusted host administrators remain outside
this boundary; a point-in-time read is not a filesystem lock.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import PurePosixPath

import gateway_startup_gate as gate
import ibkr_vendor_dns_lab as lab

EXPECTED = f"[Communication]\nPeer={lab.SEED_PEER}\nRegion={lab.SEED_REGION}\n".encode("ascii")


def _stamp(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink,
            s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def exact_seed(path):
    """Open each directory without following links; read only an exact-size regular file, then compare stable file/path stamps."""
    fds = []
    try:
        parts = PurePosixPath(path).parts
        if not parts or parts[0] != "/" or ".." in parts:
            return None
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        fds.append(os.open("/", flags))
        for part in parts[1:-1]:
            fds.append(os.open(part, flags, dir_fd=fds[-1]))
        parent = fds[-1]
        before = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_size != len(EXPECTED) or before.st_mode & 0o7022):
            return None
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
        fds.append(fd)
        if _stamp(os.fstat(fd)) != _stamp(before):
            return None
        data = os.read(fd, len(EXPECTED) + 1)
        if data != EXPECTED or _stamp(os.fstat(fd)) != _stamp(before):
            return None
        # Check the original path as well, not only the open descriptor.
        if _stamp(os.lstat(path)) != _stamp(before) or os.path.realpath(path, strict=True) != path:
            return None
        return _stamp(before)
    except (OSError, ValueError, TypeError):
        return None
    finally:
        for fd in reversed(fds):
            os.close(fd)


def verify(read, cid):
    """Return a digest bound to full container ID, pinned image, exact local volume and seed identity; otherwise None."""
    try:
        if not isinstance(cid, str) or not gate._FULL_ID.fullmatch(cid):
            return None
        def field(fmt):
            r = gate._inspect(read, fmt, cid)
            return r.stdout.strip() if r is not None and r.returncode == 0 else None
        if (field("{{.Id}}") != cid or field("{{.State.Status}}") != "created"
                or field("{{.Config.Image}}") != lab.IMAGE):
            return None
        mounts = json.loads(field("{{json .Mounts}}"))
        if not isinstance(mounts, list) or not all(isinstance(m, dict) and isinstance(m.get("Destination"), str) for m in mounts):
            return None
        dest = PurePosixPath(lab.JTS_DIR)
        touching = []
        for m in mounts:
            target = PurePosixPath(m["Destination"])
            if not target.is_absolute() or ".." in target.parts or str(target) != m["Destination"]:
                return None
            if target == dest or target in dest.parents or dest in target.parents:
                touching.append(m)
        if len(touching) != 1:
            return None
        m = touching[0]
        name = m.get("Name")
        if (m.get("Type") != "volume" or m["Destination"] != lab.JTS_DIR or m.get("RW") is not True
                or not isinstance(name, str) or not gate.VOLUME_NAME.fullmatch(name)):
            return None
        source = f"/var/lib/docker/volumes/{name}/_data"
        if m.get("Source") != source or gate._verified_mounts(read, [m], strict=True) is None:
            return None
        stamp = exact_seed(source + "/jts.ini")
        if stamp is None or field("{{.Id}}") != cid or field("{{.State.Status}}") != "created":
            return None
        return hashlib.sha256(json.dumps([cid, lab.IMAGE, name, source, stamp, EXPECTED.decode("ascii")],
                                        separators=(",", ":")).encode()).hexdigest()
    except Exception:
        return None  # fail closed, never reveal raw output/settings
