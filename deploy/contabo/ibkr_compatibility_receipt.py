"""Review-only compatibility evidence. No production receipt publisher or release.

The caller must supply fresh independent observations under a reviewed lock.
A draft is never an approval, an installation journal or proof by itself.
The existing release gate does not read this draft filename.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import secrets
import stat
import time

import ibkr_bridge_layout as layout
import ibkr_compatibility_nft as nft
import ibkr_compatibility_scratch as scratch
import ibkr_compatibility_transaction as tx
import ibkr_compatibility_adapter as adapter

PUBLICATION_ENABLED = True  # switched on for the cutover; --execute still needs the owner's confirmation and activation
DRAFT_NAME = "compatibility-review.draft.json"
MAX_FIELD = 65536
MAX_DRAFT = 4 * MAX_FIELD
ENDPOINT_FIELDS = {"schema", "processes", "gateway_id", "network", "actual",
                   "holder_interface", "network_evidence"}


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Observation:
    endpoint: dict
    filter_text: str
    guard_docs: dict
    quarantine_verified: bool
    marker_verified: bool
    activation: tuple[str, int]


@dataclass(frozen=True)
class Draft:
    contents: bytes

    @property
    def digest(self):
        return hashlib.sha256(self.contents).hexdigest()


def build_draft(plan, canonical_owned, proof, result, observe, *, clock=time.time):
    """Produce candidate bytes only for a completely verified quarantined result.

    The observations must come from the operational adapter, not receipt data.
    Two successful reads must independently match the plan and each other.
    The caller may not use this routine to grant approval or release quarantine.
    """
    if type(result) is not tx.Result or result.status != "verified_quarantined":
        raise ValueError("transaction not verified")
    # Check both rendered nft and filter plans, not just a caller-supplied hash.
    nft._check_render(plan)
    adapter.filter_argv(plan, tx._operations(plan)[0][0])
    canonical_owned = scratch.verify_canonical(plan.owned_rules, canonical_owned)
    sealed = tx.sealed_digest(plan, canonical_owned)
    if result.sealed != sealed or result.guard_fingerprints != proof.combined:
        raise ValueError("transaction result belongs to another plan or proof")
    identity = json.loads(plan.identity_json)
    expected = identity.get("endpoint_snapshot")
    if (not isinstance(expected, dict) or set(expected) != ENDPOINT_FIELDS
            or type(expected["schema"]) is not int or expected["schema"] != 1
            or expected["actual"] != identity["endpoints"]
            or expected["network_evidence"] != identity["network_evidence"]
            or expected["holder_interface"] != identity["interface"]
            or expected["network"] != identity["endpoints"]["gateway"]["network"]):
        raise ValueError("plan lacks matching bound endpoint evidence")
    processes = expected["processes"]
    if (not isinstance(processes, list) or len(processes) != 2
            or any(not isinstance(p, dict) or set(p) != {"id", "pid", "started", "netns"}
                   for p in processes)
            or processes[0]["id"] != identity["endpoints"]["gateway"]["id"]
            or processes[1]["id"] != identity["endpoints"]["backend"]["id"]
            or str(processes[0]["pid"]) != identity["holder_pid"]
            or processes[0]["netns"] != identity["holder_netns"]):
        raise ValueError("process evidence differs from plan")

    baseline = "\n".join(plan.filter_baseline) + "\n"

    def checked():
        obs = observe()
        if (type(obs) is not Observation or obs.quarantine_verified is not True
                or obs.marker_verified is not True or obs.endpoint != expected):
            raise ValueError("endpoint, marker or quarantine drift")
        host, ns = nft.expected_installed(plan, proof, obs.guard_docs)
        digest = layout.verify_installed(baseline, obs.filter_text, canonical_owned)
        if (not isinstance(obs.activation, tuple) or len(obs.activation) != 2
                or obs.activation != result.activation):
            raise ValueError("activation malformed")
        approval, expiry = obs.activation
        now = clock()
        if (type(expiry) is not int or not now < expiry <= now + 3600
                or approval != tx.activation_digest(sealed, (host, ns), expiry)):
            raise ValueError("activation mismatch or expired")
        return host, ns, digest, obs.activation

    first = checked()
    if checked() != first:
        raise ValueError("receipt evidence changed")
    host, ns, layout_digest, (approval, expiry) = first
    binding = dict(expected, host=host, namespace=ns, filter_layout=layout_digest)
    fields = {
        "filter_baseline": baseline,
        "filter_owned": canonical_owned,
        "endpoint_binding": _canonical(binding) + "\n",
        "policy_fingerprints": f"host={host}\nnamespace={ns}\n",
    }
    if any(len(v.encode()) > MAX_FIELD for v in fields.values()):
        raise ValueError("receipt field exceeds gate read limit")
    body = dict(schema=1, status="review_only_not_approval", plan_digest=plan.digest,
                sealed_digest=sealed, activation_digest=approval,
                activation_expires=expiry, quarantine_retained=True, fields=fields)
    data = (_canonical(body) + "\n").encode()
    if len(data) > MAX_DRAFT:
        raise ValueError("oversized review draft")
    return Draft(data)


def write_draft(directory_fd, draft):
    """Durably publish one review-only file into a caller-opened private dir.

    No official gate filename, path traversal, overwrite or host CLI exists.
    On error after link publication, the caller must inspect the draft; never
    assume a failed fsync means no file exists. It remains inert either way.
    """
    directory = os.fstat(directory_fd)
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
            or stat.S_IMODE(directory.st_mode) != 0o700):
        raise ValueError("private owned review directory required")
    if type(draft) is not Draft or not isinstance(draft.contents, bytes) or len(draft.contents) > MAX_DRAFT:
        raise ValueError("invalid draft")
    doc = json.loads(draft.contents)
    if (not isinstance(doc, dict) or doc.get("status") != "review_only_not_approval"
            or doc.get("quarantine_retained") is not True):
        raise ValueError("not a review-only draft")
    name = ".compatibility-draft-" + secrets.token_hex(16)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(draft.contents)
            stream.flush()
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        os.link(name, DRAFT_NAME, src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd, follow_symlinks=False)
        os.fsync(directory_fd)
    finally:
        os.unlink(name, dir_fd=directory_fd)
        os.fsync(directory_fd)
    return draft.digest
