"""Offline shared-host management inventory review; not a startup gate.

The root/Coolify management plane can control the host; container
isolation is not a boundary against these principals. Matching submitted
inventories does not prove their provenance, safety, or owner acceptance.
The existing G4 guard remains unchanged and refuses privileged peers.
"""
import re

_ID = re.compile(r"[0-9a-f]{64}")
_RISKS = frozenset({"docker_socket", "host_system_mount", "opaque_volume",
                    "privileged", "host_pid", "host_userns", "escape_capability",
                    "host_device", "host_network", "management_ssh_key"})
_FIELDS = {"id", "name", "image_id", "config_sha256", "risks"}
_APPROVAL = {"id", "name", "image_id", "config_sha256", "risks", "role"}


def _rows(rows, approved=False):
    if not isinstance(rows, list):
        raise ValueError
    out = {}
    names = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != (_APPROVAL if approved else _FIELDS):
            raise ValueError
        if any(not isinstance(row[k], str) or not _ID.fullmatch(row[k])
               for k in ("id", "image_id", "config_sha256")):
            raise ValueError
        if not isinstance(row["name"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", row["name"]):
            raise ValueError
        if row["id"] in out or row["name"] in names:
            raise ValueError
        risks = row["risks"]
        if (not isinstance(risks, list) or not all(isinstance(r, str) and r in _RISKS for r in risks)
                or len(set(risks)) != len(risks)):
            raise ValueError
        if approved and (not risks or row["role"] != "trusted_infrastructure_management"):
            raise ValueError
        names.add(row["name"])
        out[row["id"]] = {**row, "risks": sorted(risks)}
    return out


def review(before, after, expected):
    """Check stable exact peer inventory and review records, only offline."""
    base = {"inventory_consistent": False, "reviewed_management_matches": False,
            "startup_authorized": False, "cutover_authorized": False,
            "reason": "inventory_unverified"}
    try:
        first, second, approved = _rows(before), _rows(after), _rows(expected, approved=True)
        if not first or first != second:
            return {**base, "reason": "inventory_missing_or_changed"}
        risky = {k: v for k, v in first.items() if v["risks"]}
        base["inventory_consistent"] = True
        if set(risky) != set(approved):
            return {**base, "reason": "management_peer_set_mismatch"}
        for key, peer in risky.items():
            record = {k: v for k, v in approved[key].items() if k != "role"}
            if record != peer:
                return {**base, "reason": "management_peer_identity_or_risk_drift"}
        return {**base, "reviewed_management_matches": True,
                "reason": "offline_match_only_owner_and_runtime_review_required"}
    except (TypeError, ValueError, KeyError):
        return base
