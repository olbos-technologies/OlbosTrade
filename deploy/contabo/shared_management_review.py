"""Offline shared-host inventory comparison; never an approval or startup gate.

Raw inspect input stays local to the trusted collector. The shared G4 identity
and risk classifier derive all observation labels; callers cannot supply them.
Independent ID listings and timestamps are necessary consistency checks, not
proof that a collector or host administrator is honest.
"""
import math
import re

import management_exception as me
import peer_risk

_ID = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_CAPTURE = {"captured_at", "total", "container_ids", "inspect"}
_INSPECT = {"Id", "Name", "Image", "HostConfig", "Config", "Mounts"}


def _observations(capture):
    if not isinstance(capture, dict) or set(capture) != _CAPTURE:
        raise ValueError
    total, ids, rows, when = (capture[k] for k in
                             ("total", "container_ids", "inspect", "captured_at"))
    if (type(when) not in (int, float) or not math.isfinite(when) or when <= 0
            or type(total) is not int or total <= 0
            or not isinstance(ids, list) or not isinstance(rows, list)
            or len(ids) != total or len(rows) != total
            or not all(isinstance(i, str) and _ID.fullmatch(i) for i in ids)
            or len(set(ids)) != total):
        raise ValueError
    out, names = {}, set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != _INSPECT:
            raise ValueError
        cid, name, image = row["Id"], row["Name"], row["Image"]
        if not all(isinstance(v, str) for v in (cid, name, image)):
            raise ValueError
        name = name.removeprefix("/")
        image = image.removeprefix("sha256:")
        if not _NAME.fullmatch(name) or cid in out or name in names:
            raise ValueError
        ident = me.identity(cid, name, image, row["HostConfig"], row["Config"], row["Mounts"])
        if ident is None or not all(r in peer_risk.VOCAB for r in ident["risks"]):
            raise ValueError
        names.add(name)
        out[cid] = ident
    if set(out) != set(ids):
        raise ValueError
    return when, out


def review(before, after, expected, expected_names):
    """Validate two separated local reads and the independently named owner-reviewed set."""
    base = {"inventory_consistent": False, "reviewed_management_matches": False,
            "startup_authorized": False, "cutover_authorized": False,
            "reason": "inventory_unverified"}
    try:
        first_time, first = _observations(before)
        second_time, second = _observations(after)
        if second_time - first_time < 1 or first != second:
            return {**base, "reason": "inventory_missing_or_changed"}
        approved = me._rows(expected)
        if approved is None or not isinstance(expected_names, list) or not expected_names:
            return base
        if (not all(isinstance(n, str) and _NAME.fullmatch(n) for n in expected_names)
                or len(set(expected_names)) != len(expected_names)
                or set(expected_names) != {r["name"] for r in approved.values()}):
            return {**base, "reason": "owner_expected_names_mismatch"}
        risky = {k: v for k, v in first.items() if v["risks"]}
        base["inventory_consistent"] = True
        if set(risky) != set(approved):
            return {**base, "reason": "management_peer_set_mismatch"}
        _, reasons = me.accepted(list(risky.values()), approved)
        if reasons:
            return {**base, "reason": "management_peer_identity_or_risk_drift"}
        return {**base, "reviewed_management_matches": True,
                "reason": "offline_match_only_owner_and_runtime_review_required"}
    except Exception:  # fail closed; never expose raw inspect values or exception text
        return base
