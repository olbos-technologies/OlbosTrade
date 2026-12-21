"""Crash-boundary journal candidate; no live firewall runner or recovery command.

Under an exclusive operator lock, a future installer must persist an intent
BEFORE a mutation and its exact verified readback AFTER it. The seven phases
are host nft, namespace nft, then five owned filter increments. A recovery
classifier can distinguish only the recorded pre/post boundary; it cannot
authorize a rollback or adopt unexpected rules. Root can alter this journal:
hash chaining detects accidental corruption, not malicious root or tail loss.
"""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat

import ibkr_compatibility_adapter as adapter
import ibkr_compatibility_nft as nft
import ibkr_compatibility_transaction as tx

LIVE_RECOVERY_ENABLED = False
LAST = 7
LIMIT = 8192
MAX_RECORDS = 32
HEX = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"record-([0-9]{3})\.json")


def canonical(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)+"\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Position:
    phase: int
    pending: int | None
    rollback_only: bool
    head: str


def binding(plan, canonical_owned, proof, activation):
    """Bind a journal to the reviewed plan, proof and exact approval."""
    nft._check_render(plan)
    adapter.filter_argv(plan, tx._operations(plan)[0][0])
    sealed = tx.sealed_digest(plan, canonical_owned)
    if (type(proof) is not nft.GuardProof or proof.plan_digest != plan.digest
            or len(proof.per_table) != 3 or len(proof.combined) != 2
            or not all(isinstance(v, str) and HEX.fullmatch(v)
                       for v in (*proof.per_table, *proof.combined))):
        raise ValueError("invalid guard proof")
    if (not isinstance(activation, tuple) or len(activation) != 2
            or type(activation[1]) is not int
            or activation[0] != tx.activation_digest(sealed, proof.combined, activation[1])):
        raise ValueError("approval does not match plan")
    return digest(canonical(dict(plan=plan.digest, sealed=sealed, guards=proof.per_table,
                                 combined=proof.combined, activation=activation)))


def replay(records, bound):
    """Strictly replay immutable, consecutively numbered canonical records."""
    if not isinstance(bound, str) or not HEX.fullmatch(bound):
        raise ValueError("invalid binding")
    if not 1 <= len(records) <= MAX_RECORDS:
        raise ValueError("missing or oversized journal")
    phase, pending, rollback_only, head = 0, None, False, "0"*64
    for index, raw in enumerate(records):
        if not isinstance(raw, bytes) or len(raw) > LIMIT:
            raise ValueError("oversized journal record")
        obj = json.loads(raw)
        if (not isinstance(obj, dict) or canonical(obj) != raw
                or set(obj) != {"schema", "index", "binding", "previous", "kind", "phase"}
                or type(obj["schema"]) is not int or obj["schema"] != 1
                or type(obj["index"]) is not int or obj["index"] != index
                or obj["binding"] != bound or obj["previous"] != head
                or type(obj["phase"]) is not int or not 0 <= obj["phase"] <= LAST):
            raise ValueError("journal record invalid or chain mismatch")
        kind, target = obj["kind"], obj["phase"]
        if index == 0:
            if kind != "begin" or target != 0:
                raise ValueError("journal did not begin absent")
        elif kind == "intent":
            if pending is not None or abs(target-phase) != 1 or (rollback_only and target > phase):
                raise ValueError("invalid mutation boundary")
            if target < phase:
                rollback_only = True
            pending = target
        elif kind == "recover":
            # Once a crash is classified, record the observed boundary and
            # permanently prohibit any later forward mutation in this journal.
            if target != phase and target != pending:
                raise ValueError("recovery is not at the recorded boundary")
            phase, pending, rollback_only = target, None, True
        elif kind == "observed":
            if pending is None or target not in (phase, pending):
                raise ValueError("readback not at recorded boundary")
            # A failed/no-effect forward operation is never retried forward.
            if target == phase:
                rollback_only = True
            phase, pending = target, None
        else:
            raise ValueError("unknown journal event")
        head = digest(raw)
    return Position(phase, pending, rollback_only, head)


def record(records, bound, kind, phase):
    """Construct the next event only if the entire resulting history is legal."""
    previous = replay(records, bound).head if records else "0"*64
    raw = canonical(dict(schema=1, index=len(records), binding=bound,
                         previous=previous, kind=kind, phase=phase))
    replay([*records, raw], bound)
    return raw


@dataclass(frozen=True)
class LiveEvidence:
    endpoint: dict
    filter_text: str
    guards: dict
    quarantine_verified: bool
    marker_verified: bool


def observed_phase(plan, canonical_owned, proof, evidence):
    """No commands; check exact current endpoint, guards and full filter."""
    identity = json.loads(plan.identity_json)
    if (type(evidence) is not LiveEvidence or evidence.quarantine_verified is not True
            or evidence.marker_verified is not True
            or not isinstance(identity.get("endpoint_snapshot"), dict)
            or evidence.endpoint != identity["endpoint_snapshot"]):
        raise ValueError("containment or endpoint identity unverified")
    step = tx._stage(plan, canonical_owned, evidence.filter_text)
    seen = nft._state(plan, proof, evidence.guards)
    if seen == (None, None, None) and step == 0:
        return 0
    if seen == (*proof.per_table[:2], None) and step == 0:
        return 1
    if seen == proof.per_table:
        nft.expected_installed(plan, proof, evidence.guards)
        return step+2
    raise ValueError("unexpected guard/filter ordering")


def classify(records, plan, canonical_owned, proof, activation, observe):
    """If both fresh reads match the journal boundary, return evidence only.

    Expired approval can still identify a recovery boundary, never authorize
    forward execution. Persist a "recover" event for the returned phase
    before any inverse. The caller must independently revalidate before each
    future inverse. No commands, no release, no receipt publication here.
    """
    bound = binding(plan, canonical_owned, proof, activation)
    pos = replay(records, bound)
    phase = observed_phase(plan, canonical_owned, proof, observe())
    if observed_phase(plan, canonical_owned, proof, observe()) != phase:
        raise ValueError("live phase drift")
    if phase != pos.phase and phase != pos.pending:
        raise ValueError("unrecorded live change; manual investigation required")
    return phase


def _directory(fd):
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise ValueError("private owned journal directory required")


def _read(fd):
    _directory(fd)
    names = sorted(os.listdir(fd))
    if len(names) > MAX_RECORDS or any(not NAME.fullmatch(name) or name != f"record-{i:03}.json"
                                       for i, name in enumerate(names)):
        raise ValueError("unexpected or missing journal file; manual review")
    result = []
    for name in names:
        item = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            s = os.fstat(item)
            if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid()
                    or stat.S_IMODE(s.st_mode) != 0o400 or s.st_nlink != 1 or s.st_size > LIMIT):
                raise ValueError("untrusted journal record")
            data = bytearray()
            while len(data) <= LIMIT:
                chunk = os.read(item, LIMIT+1-len(data))
                if not chunk:
                    break
                data.extend(chunk)
            after = os.fstat(item)
            current = os.stat(name, dir_fd=fd, follow_symlinks=False)
            def stamp(st):
                return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_nlink,
                        st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            if len(data) != s.st_size or stamp(s) != stamp(after) or stamp(s) != stamp(current):
                raise ValueError("journal record changed")
            result.append(bytes(data))
        finally:
            os.close(item)
    if sorted(os.listdir(fd)) != names:
        raise ValueError("journal membership changed")
    return result


def read_records(fd, bound):
    _directory(fd)
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    try:
        records = _read(fd)
        replay(records, bound)
        return records
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


def append(fd, bound, expected_head, kind, phase):
    """Atomic no-clobber record, file and directory fsync. Test candidate only.

    A crash may leave a temporary file or a published record of uncertain
    durability. Any extra file causes refusal, not cleanup or mutation.
    """
    _directory(fd)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        records = _read(fd)
        head = replay(records, bound).head if records else "0"*64
        if head != expected_head:
            raise ValueError("journal head changed")
        raw = record(records, bound, kind, phase)
        name = ".pending-"+secrets.token_hex(16)
        item = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                       0o600, dir_fd=fd)
        try:
            with os.fdopen(item, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fchmod(stream.fileno(), 0o400)
                os.fsync(stream.fileno())
            os.link(name, f"record-{len(records):03}.json", src_dir_fd=fd,
                    dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(name, dir_fd=fd)
            os.fsync(fd)
        except Exception:
            # No deletion or repair after an uncertain write.
            raise
        return digest(raw)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
