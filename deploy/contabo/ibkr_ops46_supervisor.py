"""Offline startup/supervision contract. Never starts a gateway.

Callers provide explicitly scoped operations; no shell, Docker or host writes
are performed by this module. A callback is not a production kill guarantee.
"""
import hashlib
import os
import re
import stat
from ibkr_ops46_endpoint import validate

def install_policy(path, expected_digest, check, apply):
    # Read a single immutable snapshot through a no-follow descriptor.
    if not re.fullmatch("[0-9a-f]{64}",expected_digest):
        raise ValueError("approved digest required")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:
            raise ValueError("unsafe persisted policy")
        data=f.read(1024*1024+1)
    if not data or len(data)>1024*1024 or hashlib.sha256(data).hexdigest()!=expected_digest:
        raise ValueError("policy integrity mismatch")
    text=data.decode("utf-8")
    check(text)
    apply(text)

def supervise_once(expected, expected_hash, snapshot, fingerprint, contain):
    try:
        validate(expected,snapshot())
        if not re.fullmatch("[0-9a-f]{64}",expected_hash) or fingerprint()!=expected_hash:
            raise ValueError("firewall drift")
    except Exception:
        contain()
        raise RuntimeError("guard rejected; containment requested") from None

def supervise(expected, expected_hash, snapshot, fingerprint, contain, wait):
    # No automatic recovery or restart of the protected workload.
    try:
        while True:
            supervise_once(expected,expected_hash,snapshot,fingerprint,contain)
            if not wait():
                break
    finally:
        # Supervisor exit itself requests containment, including clean exit.
        contain()
