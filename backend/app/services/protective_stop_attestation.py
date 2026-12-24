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
* it is fresh (at most 15 minutes old, boundary inclusive) and not from the future (at most 60 seconds ahead of this server's clock,
  to tolerate skew between the operator's clock and the server's; boundary inclusive);
* the exit configuration is UNAMBIGUOUS (see EXIT CONFIGURATION below);
* it attests every counted cover order by perm id, and no order that is not a counted cover order;
* each attested order carries both confirmations as the boolean ``true``;
* every counted cover order has a positive perm id (without one it cannot be bound to an attestation).

EXIT CONFIGURATION. A counted stop is only as good as the other orders that can cancel, reduce or duplicate it. Exclusivity is
recognised ONLY for an explicit OCA group in which EVERY resting member of the group (any side, any contract, any account) is a
closing-side order on this contract and the broker reports the same ``oca_type`` for every member: 1 (cancel all remaining on
fill) or 3 (reduce the remaining in proportion, non-blocking), which is what IBKR reports for the application's own brackets. A
group string alone proves nothing: ``oca_type`` None, 2 or any other value, mixed types, a member on another contract or on
the opening side, or a parent/child (bracket) link, is NOT treated as exclusive, so the orders count as independent exits. A
recognised group is still refused when any member could fill for less than the whole position (a 1-share order that would cancel
a 100-share stop), and a position is refused when its independent exits together could close more than the position (two separate
full-size stops, a stop plus an independent take-profit, or a bracket whose exclusivity is not established). Every closing-side
resting order on the contract is considered, whatever its type or status. These refusals are deliberately conservative: an
ambiguous layout is never attested, and a normal bracket is therefore refused until its exclusivity is positively established
(simplify to one stop, or use an explicit type-1 OCA group); the operator may not rely on a label.

OCA PARTIAL FILLS. IBKR documents that an OCA group may cancel its other orders even when one member is only partially filled, so a
full-size type-1 group does not guarantee a surviving stop after a partial fill. This tool does not claim it does. Type 3 reduces
the stop with the position instead of cancelling it, but does not block: in a fast market both members could fill.

SCOPE. It does NOT refuse on unrelated opening-side or orphan resting orders (for example an independent 500-share BUY next to a
100-share protective stop) and it never authorises cancelling or modifying anything; it only reports their counts as
``cutover_observations``. The final cutover gate must independently refuse outstanding exposure-increasing or orphan orders and
ambiguous multi-order OCA groups unless continuous protection through the handover is demonstrated. ``attested_protected`` is
not a cutover go, and neither is CI.

WHAT AN ATTESTATION IS NOT. The fingerprint binds everything the broker read can SEE; it cannot detect a later change to the
unobservable properties (an activation window added, an order held), so a fingerprint match proves nothing about them: a fresh
operator inspection is required at each handover and each cutover step, and an old attestation must never be reused. ``attested_by``
is text the caller typed; it is not authenticated (the operator key protects the route, nothing identifies the person). The result
is a point-in-time statement: it says nothing about a restart, a DAY order's expiry at the session end, or a market closure. Whether
a different Gateway session (another client id) sees these orders and their perm ids at all is NOT established here; until real
cross-session visibility and perm-id continuity are shown, do not rely on this for production.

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


EPS = 1e-9
LIMITS = ("point_in_time_only", "fingerprint_cannot_detect_changes_to_unobservable_fields", "attested_by_is_not_authenticated",
          "fresh_operator_inspection_required_at_each_handover", "day_orders_expire_at_session_end_if_present",
          "oca_partial_fill_can_cancel_remaining_members_including_the_stop", "oca_type_3_does_not_block_simultaneous_fills",
          "unrelated_opening_and_orphan_orders_are_reported_not_refused", "attested_protected_is_not_a_cutover_go")
UNRESOLVED_BLOCKERS = ("cross_session_order_visibility_and_perm_id_continuity_unverified", "separate_owner_approval_required")


def exit_analysis(snap: dict) -> list[dict]:
    """Per held position: every closing-side resting order on the contract with its group and ``oca_type``, and the reasons the
    layout is ambiguous (empty when it is not). Call only on an authoritative snapshot."""
    resting = [r for r in snap["orders"] if ar._is_resting(r)]
    resting_ids = {r["order_id"] for r in resting if r.get("order_id") is not None}
    by_oca: dict = {}
    for o in resting:
        if o.get("oca_group"):
            by_oca.setdefault(o["oca_group"], []).append(o)
    result = []
    for p in snap["positions"]:
        qty = float(p["quantity"])
        if qty == 0.0:
            continue
        size, close = abs(qty), ("SELL" if qty > 0 else "BUY")
        exits = [o for o in resting if o["account"] == p["account"] and o["con_id"] == p["con_id"] and o["action"] == close]
        exit_ids = {id(o) for o in exits}
        counted = {id(o) for o in exits if o["order_type"] in ar.STOP_ORDER_TYPES and ar._counts_as_protection(o, resting_ids)}
        problems, exclusive = [], {}
        for name, members in by_oca.items():
            mine = [m for m in members if id(m) in exit_ids]
            if not mine or len(members) == 1:
                continue                                        # not ours, or a group of one: nothing to exclude
            if len(mine) != len(members):
                problems.append("oca_group_has_member_that_is_not_a_closing_order_on_this_contract")
            elif {m.get("oca_type") for m in members} not in ({1}, {3}):
                problems.append("oca_semantics_not_established")
            else:
                exclusive[name] = members
                if any(id(m) in counted for m in members) and any(float(m["remaining"]) + EPS < size for m in members):
                    problems.append("exit_group_member_smaller_than_position")
        # A recognised exclusive group counts once (its largest member); every other exit counts in full.
        total = sum(max(float(m["remaining"]) for m in members) for members in exclusive.values())
        total += sum(float(o["remaining"]) for o in exits if o.get("oca_group") not in exclusive)
        if total > size + EPS:
            problems.append("independent_exits_exceed_position")
        result.append({
            "symbol": p["symbol"], "sec_type": p["sec_type"], "con_id": p["con_id"], "quantity": qty,
            "exit_orders": sorted(({"perm_id": o.get("perm_id") or 0, "order_id": o.get("order_id"), "order_type": o["order_type"],
                                    "remaining": float(o["remaining"]), "stop_price": o.get("stop_price"), "limit_price": o.get("limit_price"),
                                    "tif": o.get("tif"), "good_till_date": o.get("good_till_date"), "status": o["status"],
                                    "oca_group": o.get("oca_group"), "oca_type": o.get("oca_type"), "parent_id": o.get("parent_id"),
                                    "counted_as_cover": id(o) in counted} for o in exits), key=lambda r: (r["perm_id"], r["order_id"] or 0)),
            "oca_groups": {o["oca_group"]: [{"perm_id": m.get("perm_id") or 0, "con_id": m["con_id"], "action": m["action"],
                                             "order_type": m["order_type"], "remaining": float(m["remaining"]), "oca_type": m.get("oca_type")}
                                            for m in by_oca[o["oca_group"]]] for o in exits if o.get("oca_group")},
            "ambiguity": sorted(set(problems))})
    return sorted(result, key=lambda r: r["con_id"])


def cutover_observations(snap: dict) -> dict:
    """Counts the final cutover gate must examine and this tool deliberately does NOT refuse on: resting orders that are not a
    closing-side order on a held contract (exposure-increasing or orphan orders) and multi-order OCA groups. Counts only: a zero is
    not clearance, and nothing here authorises cancelling or changing any order."""
    resting = [r for r in snap["orders"] if ar._is_resting(r)]
    held = {(p["account"], p["con_id"]): ("SELL" if float(p["quantity"]) > 0 else "BUY") for p in snap["positions"] if float(p["quantity"]) != 0.0}
    other = [o for o in resting if held.get((o["account"], o["con_id"])) != o["action"]]
    groups: dict = {}
    for o in resting:
        if o.get("oca_group"):
            groups[o["oca_group"]] = groups.get(o["oca_group"], 0) + 1
    return {"resting_orders_not_closing_a_held_position": len(other),
            "multi_order_oca_groups": sum(1 for n in groups.values() if n > 1), "not_a_cutover_go": True}


def checklist(snap: Any, verdict: ar.Verdict, expected_account: str) -> dict:
    """What a person must look at. Empty (with a reason) unless the snapshot is authoritative."""
    if not verdict.authoritative:
        return {"available": False, "reason": "snapshot_not_authoritative", "orders": []}
    try:
        orders = cover_orders(snap, expected_account)
    except Exception:                                           # noqa: BLE001 - never raise
        return {"available": False, "reason": "internal_error", "orders": []}
    try:
        exits = exit_analysis(snap)
    except Exception:                                           # noqa: BLE001
        return {"available": False, "reason": "internal_error", "orders": []}
    return {"available": True, "fingerprint": verdict.fingerprint, "orders": orders, "positions": exits,
            "limits": list(LIMITS), "open_blockers": list(UNRESOLVED_BLOCKERS), "cutover_observations": cutover_observations(snap),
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
        for item in exit_analysis(snap):
            if item["ambiguity"]:
                reasons.append("ambiguous_exit_configuration")
                reasons.extend(item["ambiguity"])
        if reasons:
            return {**base, "reasons": sorted(set(reasons))}
        return {**base, "status": "attested_protected", "reasons": [], "attested_by": parsed["by"],
                "attested_at": attestation["attested_at"], "fingerprint": verdict.fingerprint,
                "limits": ["person_attested_not_observed", *LIMITS], "open_blockers": list(UNRESOLVED_BLOCKERS),
                "cutover_observations": cutover_observations(snap)}
    except Exception as exc:                                    # noqa: BLE001 - doubt is never protection
        return {**base, "reasons": [f"internal_error:{type(exc).__name__}"]}
