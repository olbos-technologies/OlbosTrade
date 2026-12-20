"""G4 exact-identity management exception for the shared Contabo VPS (shipped DISABLED).

The owner has accepted the existing Coolify management plane as trusted infrastructure on this host. The G4 audit still refuses every peer
that can reach the host (a docker-socket mount, a host path, privileges). This module lets the audit accept EXACTLY the reviewed peers and
no others, without weakening any other check:

* a peer is accepted only when its full container id, name, resolved image id, risk labels and the digest of its whole effective
  configuration equal a row in a root-owned approval file the owner writes (``/etc/olbos/management-exception.json``, mode 0400/0600, no
  symlink, an exact decision sentence, expiring within 14 days). Any change to the container (a redeploy, an image update, a new mount,
  a new capability) changes its identity and the exception no longer applies: the audit refuses again until the owner re-reviews;
* the risk labels come from ``peer_risk.labels`` applied to the live inspect data, never from the file or the caller;
* a risky peer that is not approved, an approved row with no live peer, an ordinary peer listed as management, a duplicate, or any
  malformed row refuses;
* the digest of the accepted set is part of the gate's verified state (and so of the owner's activation), so approving a different set
  invalidates an existing activation.

ENABLED (separate reviewed change, on the owner's approval of 2026-12-20): ``MANAGEMENT_EXCEPTION_ENABLED`` is True, so the audit and the start tool load
``/etc/olbos/management-exception.json``. Enabling changes nothing without that file: with no file, or an expired, loose, malformed or mismatched one, the
audit refuses exactly as before and adds its own "management approval document is valid" failure. It enables nothing else (the start tool, the firewall tool and
the cutover gate keep their own locks, asserted by tests). This module never starts, stops or changes anything, and it does not decide that the Coolify
plane is trustworthy: that is the owner's recorded decision, which the file represents. A missing approval refuses even without risky peers.
The distinct ordinary-app role requires live bind verification and never inherits management trust.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

import gateway_startup_gate as gate
import peer_risk
import reviewed_app_bind

MANAGEMENT_EXCEPTION_ENABLED = True           # enabled by a separate reviewed change on the owner's approval of 2026-12-20; it still needs the owner's valid, unexpired approval FILE; asserted by tests
APPROVAL_FILE = "/etc/olbos/management-exception.json"
DECISION = "owner accepts the Coolify management plane on this host as trusted infrastructure"
ROLE = "trusted_infrastructure_management"
MANAGEMENT_NAMES = frozenset({"coolify", "coolify-proxy", "coolify-sentinel"})

def role_for(name):
    if isinstance(name, str) and name in MANAGEMENT_NAMES:
        return ROLE
    if name == reviewed_app_bind.APP:
        return reviewed_app_bind.ROLE
    return None

MAX_VALIDITY_SECONDS = 14 * 24 * 3600
NONE = "none"
_HEX = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
ROW_KEYS = {"id", "name", "image_id", "config_sha256", "risks", "role"}
CRON_FILE = re.compile(r"/etc/(crontab|cron\.(d|hourly|daily|weekly|monthly)/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})")
CRON_WORDS = re.compile(r"gateway|ibkr", re.I)                  # the intent of the audit's cron check; an exception never covers these


def _rows(rows):
    """Validate approved rows; returns {id: row} or None when anything is malformed."""
    if not isinstance(rows, list) or not rows or len(rows) > 64:
        return None
    out, names = {}, set()
    for r in rows:
        if not (isinstance(r, dict) and set(r) == ROW_KEYS and isinstance(r.get("name"), str) and role_for(r["name"]) is not None and r["role"] == role_for(r["name"])):
            return None
        if not all(isinstance(r[k], str) and _HEX.fullmatch(r[k]) for k in ("id", "image_id", "config_sha256")):
            return None
        risks = r["risks"]
        if not (isinstance(_n := r["name"], str) and _NAME.fullmatch(_n)) or r["id"] in out or r["name"] in names:
            return None
        if not (isinstance(risks, list) and risks and len(set(risks)) == len(risks) and all(x in peer_risk.VOCAB for x in risks)):
            return None
        if r["role"] == reviewed_app_bind.ROLE and risks != ["host_system_mount"]:
            return None
        names.add(r["name"])
        out[r["id"]] = {**{k: r[k] for k in ROW_KEYS - {"risks"}}, "risks": sorted(risks)}
    return out


def _cron_rows(rows):
    """Validate the optional approved cron files: {path: sha256} (empty when absent) or None when anything is malformed."""
    if rows is None:
        return {}
    if not isinstance(rows, list) or not rows or len(rows) > 16:
        return None
    out = {}
    for r in rows:
        if not (isinstance(r, dict) and set(r) == {"path", "sha256"} and isinstance(r["path"], str) and CRON_FILE.fullmatch(r["path"])
                and isinstance(r["sha256"], str) and _HEX.fullmatch(r["sha256"]) and r["path"] not in out):
            return None
        out[r["path"]] = r["sha256"]
    return out


def load_snapshot(path=APPROVAL_FILE, owner_uid: int = 0, lstat=os.lstat, clock=time.time):
    """Validate peers AND cron from one stable document; any malformed field refuses both."""
    try:
        data = gate._bounded_trusted_bytes(path, owner_uid, lstat, private=True)
        if data is None:
            return None

        def unique(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("duplicate JSON key")
            return obj

        doc = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        keys = set(doc) if isinstance(doc, dict) else set()
        if not (keys in ({"decision", "expires", "peers"}, {"decision", "expires", "peers", "cron_files"}) and doc["decision"] == DECISION):
            return None
        expires, now = doc["expires"], clock()
        if not (type(expires) is int and now < expires <= now + MAX_VALIDITY_SECONDS):
            return None
        peers = _rows(doc["peers"])
        cron = {} if "cron_files" not in doc else (_cron_rows(doc["cron_files"]) if doc["cron_files"] is not None else None)
        return (peers, cron) if peers is not None and cron is not None else None
    except Exception:  # fail closed; never print input or exception
        return None


def load(path=APPROVAL_FILE, owner_uid: int = 0, lstat=os.lstat, clock=time.time):
    snapshot = load_snapshot(path, owner_uid, lstat, clock)
    return snapshot[0] if snapshot is not None else None


def load_cron(path=APPROVAL_FILE, owner_uid: int = 0, lstat=os.lstat, clock=time.time):
    snapshot = load_snapshot(path, owner_uid, lstat, clock)
    return snapshot[1] if snapshot is not None else None


def cron_accepts(path: str, data: bytes, approved_cron) -> bool:
    """True when this exact file (path and bytes) was reviewed and its live lines never mention the gateway or ibkr."""
    try:
        want = (approved_cron or {}).get(path)
        text = data.decode("utf-8")
        live = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
        return want is not None and hashlib.sha256(data).hexdigest() == want and CRON_WORDS.search(live) is None
    except Exception:                                           # noqa: BLE001
        return False


def identity(cid: str, name: str, image_id: str, host_config, config, mounts):
    """The live identity row of one container (without role), or None when it cannot be read."""
    risks = peer_risk.labels(host_config, mounts)
    digest = gate.config_digest(host_config, config, mounts) if risks is not None and isinstance(config, dict) else None
    if risks is None or digest is None or not all(isinstance(v, str) and _HEX.fullmatch(v) for v in (cid, image_id)):
        return None
    return {"id": cid, "name": name, "image_id": image_id, "config_sha256": digest, "risks": risks}


def accepted(live, approved, *, verified_app_binds=()):
    """(set of container ids accepted, sorted reason codes). `live` is the list of identity rows of every RISKY peer."""
    reasons, ok = set(), set()
    if approved is None:
        return ok, ["no_approval"] if live else []
    seen = set()
    for row in live:
        want = approved.get(row["id"])
        seen.add(row["id"])
        if want is None:
            reasons.add("risky_peer_not_approved")
        elif {k: want[k] for k in want if k != "role"} != row:
            reasons.add("approved_peer_identity_or_risk_drift")
        elif role_for(row["name"]) is None or want.get("role") != role_for(row["name"]):
            reasons.add("peer_role_not_permitted")
        elif want["role"] == reviewed_app_bind.ROLE and (row["id"] not in verified_app_binds or row["risks"] != ["host_system_mount"]):
            reasons.add("ordinary_app_bind_not_runtime_verified")
        else:
            ok.add(row["id"])
    if set(approved) - seen:
        reasons.add("approved_peer_not_present_or_not_risky")
    return ok, sorted(reasons)


def digest(approved, cron=None) -> str:
    """The value the gate pins for the accepted set (and so the owner's activation binds): 'none' when nothing is accepted. The accepted
    cron files are part of it, so approving a different set invalidates an existing activation; without any, the value is unchanged."""
    if not approved and not cron:
        return NONE
    peers = sorted((approved or {}).values(), key=lambda r: r["id"])
    body = peers if not cron else {"peers": peers, "cron": sorted(cron.items())}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

