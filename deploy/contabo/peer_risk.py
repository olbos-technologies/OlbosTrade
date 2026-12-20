"""Shared, pure classifier: which host-reaching risks does a peer container carry, derived from its inspect data (never supplied).

One implementation for every consumer (the G4 management exception here, and the offline management review), so the label sets cannot
diverge. It reads nothing, runs nothing and never raises: unreadable or unexpected input returns None, which every caller treats as
"cannot be accepted". Labels are a closed vocabulary; a peer with no labels is an ordinary peer.
"""
from __future__ import annotations

import os
import re

VOCAB = frozenset({
    "docker_socket", "host_system_mount", "opaque_volume", "privileged", "host_pid", "host_userns", "host_ipc", "host_uts",
    "host_cgroupns", "host_network", "escape_capability", "host_device", "unconfined_security", "management_ssh_key"})
ESCAPE_CAPS = frozenset({"ALL", "SYS_ADMIN", "SYS_PTRACE", "SYS_MODULE", "SYS_RAWIO", "DAC_READ_SEARCH", "SYS_BOOT", "BPF", "MKNOD"})
SYSTEM_ROOTS = ("/etc", "/proc", "/sys", "/dev", "/root", "/boot", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/var/lib/docker", "/var/lib/containerd")
HOST_ROOTS = ("/", "/var", "/run", "/var/run")
VOLUME_ROOT = "/var/lib/docker/volumes/"
_SSH = re.compile(r"(^|/)\.?ssh(/|$)|(^|/)authorized_keys$|(^|/)id_[a-z0-9]+$")      # ``ssh`` without a dot too: Coolify keeps its root keys in <data>/ssh
_VOLUME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def _path(value):
    if not isinstance(value, str) or not value.startswith("/") or "\0" in value:
        return None
    return os.path.normpath(value)


def _source_labels(source: str) -> set[str]:
    p = _path(source)
    if p is None:
        return {"host_system_mount"}
    out = set()
    if p.endswith("docker.sock") or p.endswith("containerd.sock") or p.endswith("podman.sock"):
        out.add("docker_socket")
    if p in HOST_ROOTS or any(p == r or p.startswith(r + "/") for r in SYSTEM_ROOTS):
        out.add("host_system_mount")
    if _SSH.search(p):
        out.add("management_ssh_key")
    return out


def _named_volumes(mounts) -> set:
    """Names of the volume-type mounts. A ``Binds`` entry whose source is one of these is a named volume, not a host path."""
    return {m["Name"] for m in mounts if isinstance(m, dict) and m.get("Type") == "volume" and isinstance(m.get("Name"), str)}


def labels(host_config, mounts) -> list[str] | None:
    """Sorted risk labels of one container, or None when its configuration cannot be read as expected."""
    try:
        if not isinstance(host_config, dict) or not isinstance(mounts, list):
            return None
        out: set[str] = set()
        if host_config.get("Privileged") is not False:
            out.add("privileged")
        for key, mode, label in (("PidMode", "host", "host_pid"), ("UsernsMode", "host", "host_userns"), ("IpcMode", "host", "host_ipc"),
                                 ("UTSMode", "host", "host_uts"), ("CgroupnsMode", "host", "host_cgroupns"),
                                 ("NetworkMode", "host", "host_network")):
            if host_config.get(key) == mode:
                out.add(label)
        caps = host_config.get("CapAdd") or []
        if not isinstance(caps, list) or any(str(c).upper().removeprefix("CAP_") in ESCAPE_CAPS for c in caps):
            out.add("escape_capability")
        opts = host_config.get("SecurityOpt") or []
        if not isinstance(opts, list) or any(not isinstance(o, str) or "unconfined" in o.lower() or o.lower().replace(":", "=") == "label=disable"
                                             for o in opts):
            out.add("unconfined_security")
        if host_config.get("Devices") or host_config.get("DeviceCgroupRules"):
            out.add("host_device")
        volumes = _named_volumes(mounts)
        for bind in host_config.get("Binds") or []:
            source = str(bind).split(":", 1)[0]
            if _VOLUME_NAME.fullmatch(source) and source in volumes:
                continue                                        # a named volume: judged through its ``Mounts`` entry below, not as a host path
            out |= _source_labels(source)
        for m in mounts:
            if not isinstance(m, dict) or not isinstance(m.get("Destination"), str):
                return None
            dest = m["Destination"]
            if dest.endswith("docker.sock"):
                out.add("docker_socket")
            kind, source = m.get("Type"), m.get("Source")
            if kind == "bind":
                out |= _source_labels(source)
            elif kind == "volume":
                p = _path(source)
                if p is None or not (p + "/").startswith(VOLUME_ROOT):
                    out.add("opaque_volume")
            elif kind != "tmpfs":
                out.add("opaque_volume")
        return sorted(out)
    except Exception:                                           # noqa: BLE001 - never raises; unreadable means "cannot accept"
        return None
