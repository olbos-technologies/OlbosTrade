"""Narrow read-only ordinary-app exception candidate; never changes host state.

Only the existing MCFinancial club bind is eligible. This is NOT a management
principal. Verify the effective Docker configuration and a bounded metadata-only
walk of the actual tree; root/Coolify remain trusted and can change it later.
"""
from __future__ import annotations

import os
import re
import stat

import peer_risk

APP = "mcfinancial-app-1"
SOURCE = "/root/mcfinancial/club"
DEST = "/app/club"
ROLE = "reviewed_readonly_app_bind"
MAX_ENTRIES = 10000
MAX_DEPTH = 24
MAX_MOUNTINFO = 2 * 1024 * 1024


def exact_config(name, host, mounts):
    """No extra mount, host namespace, capability or device exception."""
    if name != APP or not isinstance(host, dict) or not isinstance(mounts, list) or len(mounts) != 1:
        return False
    m = mounts[0]
    if not isinstance(m, dict) or any(m.get(k) != v for k, v in {
        "Type": "bind", "Source": SOURCE, "Destination": DEST, "Propagation": "rprivate"
    }.items()) or m.get("RW") is not False:
        return False
    if host.get("Binds") not in ([f"{SOURCE}:{DEST}:ro"], [f"{SOURCE}:{DEST}:ro,rprivate"]):
        return False
    if any(host.get(k) for k in ("Mounts", "VolumesFrom", "CapAdd", "Devices", "DeviceRequests",
                                  "DeviceCgroupRules", "Links", "SecurityOpt")):
        return False
    if host.get("Runtime") not in (None, "", "runc", "io.containerd.runc.v2"):
        return False
    if host.get("Privileged") is not False:
        return False
    if any(host.get(k) not in (None, "", "private") for k in ("PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode")):
        return False
    if not isinstance(host.get("NetworkMode"), str) or host["NetworkMode"] == "host" or host["NetworkMode"].startswith("container:"):
        return False
    return peer_risk.labels(host, mounts) == ["host_system_mount"]


def _mounts_clear(source, read_mountinfo):
    raw = read_mountinfo()
    if not isinstance(raw, str) or not raw or len(raw) > MAX_MOUNTINFO:
        return False
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 10 or "-" not in fields[6:]:
            return False
        # Linux mountinfo escapes whitespace and backslashes using octal.
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        if not path.startswith("/") or path == source or path.startswith(source + "/"):
            return False
    return True


def _read_mountinfo():
    with open("/proc/self/mountinfo", encoding="utf-8") as f:
        return f.read(MAX_MOUNTINFO + 1)


def _safe(st, uid):
    return st.st_uid == uid and not st.st_mode & 0o022


def _leaf_safe(st):
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and not st.st_mode & 0o7000


def _signature(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_gid,
            st.st_nlink, st.st_mtime_ns, st.st_ctime_ns)


def metadata_safe(source=SOURCE, owner_uid=0, read_mountinfo=_read_mountinfo):
    """No symlinks, sockets, devices, nested mounts, unsafe owners/modes or hardlinks.

    Open directories by fd without following links; never open file contents.
    A changed tree or unreadable/overlarge scan refuses. This is a point-in-time
    check, not a defense against a trusted root operator changing it later.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = None
    count = 0

    def walk(dfd, dev, depth):
        nonlocal count
        if depth > MAX_DEPTH:
            return False
        before = os.fstat(dfd)
        if before.st_dev != dev or not _safe(before, owner_uid):
            return False
        with os.scandir(dfd) as entries:
            for entry in entries:
                count += 1
                if count > MAX_ENTRIES:
                    return False
                st = entry.stat(follow_symlinks=False)
                if st.st_dev != dev or not _safe(st, owner_uid):
                    return False
                if stat.S_ISDIR(st.st_mode):
                    child = os.open(entry.name, flags, dir_fd=dfd)
                    try:
                        if _signature(st) != _signature(os.fstat(child)) or not walk(child, dev, depth + 1):
                            return False
                    finally:
                        os.close(child)
                elif not _leaf_safe(st):
                    return False
                if _signature(st) != _signature(os.stat(entry.name, dir_fd=dfd, follow_symlinks=False)):
                    return False
        return _signature(before) == _signature(os.fstat(dfd))

    try:
        if os.path.normpath(source) != source or not source.startswith("/") or source == "/" or not _mounts_clear(source, read_mountinfo):
            return False
        fd = os.open("/", flags)
        if not _safe(os.fstat(fd), owner_uid):
            return False
        for part in source.split("/")[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if not _safe(os.fstat(fd), owner_uid):
                return False
        before = os.fstat(fd)
        return (walk(fd, before.st_dev, 0)
                and _signature(before) == _signature(os.stat(source, follow_symlinks=False))
                and _mounts_clear(source, read_mountinfo))
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    finally:
        if fd is not None:
            os.close(fd)


def eligible(name, host, mounts):
    return exact_config(name, host, mounts) and metadata_safe()
