"""Protective-stop verification: what can be observed, what a person must attest, and the only claim that follows.

THE GAP. ``authoritative_reconciliation`` can show that an account holds positions, that resting orders exist, and that an active,
plain, unrestricted stop of sufficient quantity covers each position (``cover_observed_unverified``). It cannot show three
properties of a stop: that it has no scheduled activation window (``activeStartTime`` / ``activeStopTime``) and that it has been
transmitted. The TWS ``openOrder`` message does not carry them (ib_insync 0.9.86's decoder, like IBKR's own decoder for the
message layout it reads, has no such fields), so no decoder change can fix this; the authoritative module pins that fact in a test.

WHAT THIS MODULE DOES. It lets a PERSON close that gap, safely. ``checklist`` lists exactly the orders that were counted as cover
(stable perm id, contract, side, remaining quantity, stop price, time in force) together with the snapshot fingerprint. The person
looks at each one in TWS or the IBKR portal and confirms the two unobservable properties. ``verify`` accepts that attestation and
returns ``attested_protected`` ONLY when all of these hold:

* the snapshot is authoritative and no position is under-covered;
* the attestation names the CURRENT fingerprint, so any change to a position or a resting order invalidates it;
* it is fresh (default 15 minutes) and not from the future;
* it attests every counted cover order by perm id, and no order that is not a counted cover order;
* each attested order carries both confirmations as the boolean ``true``;
* every counted cover order has a positive perm id (without one it cannot be bound to an attestation).

Anything else is ``cover_observed_unverified`` (or ``unprotected`` / ``not_authoritative``) with stable reason codes. The result is
point-in-time and rests on a person's attestation, never on observation: ``full_protection_verified`` stays False in the
reconciliation verdict, and this module's result says ``basis: operator_attestation_of_unobservable_fields``. It never raises on
hostile input and has no broker access.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.services import authoritative_reconciliation as ar

MAX_AGE = timedelta(minutes=15)
MAX_FUTURE = timedelta(minutes=1)
BASIS = "operator_attestation_of_unobservable_fields"
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_FP = re.compile(r"[0-9a-f]{64}")


def cover_orders(snap: dict, expected_account: str) -> list[dict]:
    """The orders that ``assess`` counted as cover: closing-side, counted stop orders on a held contract, excluding OCA groups that
    span contracts. Deterministic order. Call only on an authoritative snapshot."""
    resting = [r for r in snap["orders"] if ar._is_resting(r)]
    resting_ids = {r["order_id"] for r in resting if r.get("order_id") is not None}
    spanning = {g for g, members in ar._oca_contracts(resting).items() if len(members) > 1}
    out = []
    for p in snap["positions"]:
        qty = float(p["quantity"])
        if qty == 0.0:
            continue
        close = "SELL" if qty > 0 else "BUY"
        for o in resting:
            if (o["account"] == p["account"] and o["con_id"] == p["con_id"] and o["order_type"] in ar.STOP_ORDER_TYPES
                    and o["action"] == close and ar._counts_as_protection(o, resting_ids) and o.get("oca_group") not in spanning):
                out.append({"perm_id": o.get("perm_id") or 0, "order_id": o.get("order_id"), "symbol": o["symbol"],
                            "sec_type": o["sec_type"], "con_id": o["con_id"], "action": o["action"], "order_type": o["order_type"],
                            "remaining": float(o["remaining"]), "stop_price": o.get("stop_price"), "tif": o.get("tif"),
                            "status": o["status"]})
    return sorted(out, key=lambda r: (r["con_id"], r["perm_id"], r["order_id"] or 0))


def checklist(snap: Any, verdict: ar.Verdict, expected_account: str) -> dict:
    """What a person must look at. Empty (with a reason) unless the snapshot is authoritative."""
    if not verdict.authoritative:
        return {"available": False, "reason": "snapshot_not_authoritative", "orders": []}
    try:
        orders = cover_orders(snap, expected_account)
    except Exception:                                           # noqa: BLE001 - never raise
        return {"available": False, "reason": "internal_error", "orders": []}
    return {"available": True, "fingerprint": verdict.fingerprint, "orders": orders,
            "confirm_each": ["transmitted", "no_active_time_window"],
            "attestation_shape": {"fingerprint": "<this fingerprint>", "attested_at": "YYYY-MM-DDTHH:MM:SSZ (UTC)",
                                  "attested_by": "<who looked, 1-64 characters>",
                                  "orders": [{"perm_id": "<int>", "transmitted": True, "no_active_time_window": True}]},
            "valid_for_minutes": int(MAX_AGE.total_seconds() // 60)}


def _parse_attestation(att: Any) -> tuple[Optional[dict], list[str]]:
    reasons: list[str] = []
    if not isinstance(att, dict) or set(att) != {"fingerprint", "attested_at", "attested_by", "orders"}:
        return None, ["attestation_malformed"]
    if not (isinstance(att["fingerprint"], str) and _FP.fullmatch(att["fingerprint"])):
        reasons.append("attestation_fingerprint_malformed")
    by = att["attested_by"]
    if not (isinstance(by, str) and by.strip() == by and 1 <= len(by) <= 64 and by.isprintable()):
        reasons.append("attestation_attester_malformed")
    when = None
    if isinstance(att["attested_at"], str) and _TIME.fullmatch(att["attested_at"]):
        try:
            when = datetime.strptime(att["attested_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            when = None
    if when is None:
        reasons.append("attestation_time_malformed")
    items = att["orders"]
    perm: dict[int, dict] = {}
    if not isinstance(items, list) or not items or len(items) > 10_000:
        reasons.append("attestation_orders_malformed")
    else:
        for it in items:
            ok = (isinstance(it, dict) and set(it) == {"perm_id", "transmitted", "no_active_time_window"}
                  and isinstance(it["perm_id"], int) and not isinstance(it["perm_id"], bool) and 0 < it["perm_id"] <= 2**53
                  and it["transmitted"] is True and it["no_active_time_window"] is True and it["perm_id"] not in perm)
            if not ok:
                reasons.append("attestation_order_entry_malformed")
                break
            perm[it["perm_id"]] = it
    if reasons:
        return None, sorted(set(reasons))
    return {"fingerprint": att["fingerprint"], "when": when, "perm_ids": set(perm), "by": by}, []


def verify(snap: Any, verdict: ar.Verdict, expected_account: str, attestation: Any, now: datetime) -> dict:
    """Judge protection for one snapshot and an optional attestation. ``now`` is injected (timezone-aware UTC)."""
    base = {"status": "cover_observed_unverified", "basis": BASIS, "reasons": [], "point_in_time": True}
    try:
        if not verdict.authoritative:
            return {**base, "status": "not_authoritative", "reasons": ["snapshot_not_authoritative"]}
        if verdict.unprotected_positions:
            return {**base, "status": "unprotected", "reasons": ["observed_cover_insufficient"]}
        if verdict.positions == 0:
            return {**base, "status": "no_positions", "reasons": []}
        if attestation is None:
            return {**base, "reasons": ["no_attestation"]}
        parsed, reasons = _parse_attestation(attestation)
        if parsed is None:
            return {**base, "reasons": reasons}
        if not isinstance(now, datetime) or now.tzinfo is None:
            return {**base, "reasons": ["clock_unavailable"]}
        if parsed["fingerprint"] != verdict.fingerprint:
            reasons.append("attestation_is_for_a_different_snapshot")
        age = now - parsed["when"]
        if age > MAX_AGE:
            reasons.append("attestation_stale")
        if age < -MAX_FUTURE:
            reasons.append("attestation_from_the_future")
        covers = cover_orders(snap, expected_account)
        if not covers or any(c["perm_id"] <= 0 for c in covers):
            reasons.append("cover_order_without_perm_id")
        else:
            need = {c["perm_id"] for c in covers}
            if len(need) != len(covers):
                reasons.append("duplicate_perm_id_among_cover_orders")
            if need - parsed["perm_ids"]:
                reasons.append("cover_order_not_attested")
            if parsed["perm_ids"] - need:
                reasons.append("attested_order_is_not_a_cover_order")
        if reasons:
            return {**base, "reasons": sorted(set(reasons))}
        return {**base, "status": "attested_protected", "reasons": [], "attested_by": parsed["by"],
                "attested_at": attestation["attested_at"], "fingerprint": verdict.fingerprint,
                "limits": ["person_attested_not_observed", "point_in_time_only"]}
    except Exception as exc:                                    # noqa: BLE001 - doubt is never protection
        return {**base, "reasons": [f"internal_error:{type(exc).__name__}"]}
