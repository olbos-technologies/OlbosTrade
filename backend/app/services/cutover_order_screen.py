"""Strict, offline screening of observed order layouts for migration.

This intentionally supports only flat accounts without resting orders, or
positions whose every contract has exactly one active, plain GTC stop of exact
size, alone or with exactly one take-profit: an active, unrestricted GTC LMT of
the same exact size in the same two-member OCA group of type 3. Type 3 reduces
the other order in proportion to a fill, so a partial take-profit leaves a stop
for the rest; type 1 may cancel the stop and is refused, as is any other linked
layout. A refusal is a reason
to stop, not to change an order. A pass is NOT evidence of continuous
protection, snapshot provenance, operator attestation, session continuity,
or authority to start a gateway or cut over.
"""
from decimal import Decimal
from typing import Any

from app.services import authoritative_reconciliation as ar


def _contract_identity(row: dict) -> tuple:
    """IBKR sends right "?" on a non-option ORDER and nothing on its position (seen 2026-12-23); on options "?" stays a mismatch."""
    right = row.get("right")
    if right == "?" and row.get("sec_type") not in ar.OPTION_SEC_TYPES:
        right = None
    return (row.get("symbol"), row.get("sec_type"), row.get("expiry"), row.get("strike"), right)


def _plain_take_profit(order: dict) -> bool:
    price = ar._num(order.get("limit_price"), 0.0, ar._MAX_PRICE)
    return (order["order_type"] == "LMT" and order["status"] in ar.ACTIVE_STATUSES and price is not None and price > 0.0
            and order.get("why_held") == "" and order["conditions_count"] == 0 and ar._unrestricted(order))


def _is_reducing_pair(group: list, members: dict) -> bool:
    """The two orders are the whole of one OCA group, and both say type 3."""
    name = group[0].get("oca_group")
    return (bool(name) and all(o.get("oca_group") == name and o.get("oca_type") == 3 for o in group)
            and len(members[name]) == 2)


def screen(snapshot: Any, expected_account: str) -> dict:
    """Return fixed reason labels and aggregate counts, never account/order IDs."""
    result = {"observation_passed": False, "cutover_authorized": False,
              "positions": 0, "resting_orders": 0, "fingerprint": None, "reasons": []}
    try:
        verdict = ar.assess(snapshot, expected_account)
        if not verdict.authoritative:
            return {**result, "reasons": ["snapshot_not_authoritative"]}
        if not verdict.fingerprint:
            return {**result, "reasons": ["snapshot_fingerprint_missing"]}
        result["fingerprint"] = verdict.fingerprint
        held = {(p["account"], p["con_id"]): p for p in snapshot["positions"]
                if Decimal(str(p["quantity"])) != 0}
        orders = [o for o in snapshot["orders"] if ar._is_resting(o)]
        result.update(positions=len(held), resting_orders=len(orders))
        reasons = set()
        if verdict.unprotected_positions:
            reasons.add("observed_cover_insufficient")
        ids = {o["order_id"] for o in orders if o["order_id"] is not None}
        by_contract = {key: [] for key in held}
        for order in orders:
            key = (order["account"], order["con_id"])
            position = held.get(key)
            if position is None:
                reasons.add("orphan_resting_order")
                continue
            by_contract[key].append(order)
            if _contract_identity(order) != _contract_identity(position):
                reasons.add("contract_metadata_mismatch")
            qty = Decimal(str(position["quantity"]))
            if order["action"] != ("SELL" if qty > 0 else "BUY"):
                reasons.add("exposure_increasing_order")
            if order.get("parent_id") is not None:
                reasons.add("linked_order_not_supported")
            if not ar._is_int(order.get("perm_id"), 1):
                reasons.add("stable_perm_id_missing")
            if order.get("tif") != "GTC":
                reasons.add("non_gtc_order")
            if order.get("transmit") is not True:
                reasons.add("transmission_not_confirmed")
            # A True transmit value may be only the decoder default.
            if not ar._counts_as_protection(order, ids) and not _plain_take_profit(order):
                reasons.add("order_not_observed_active_plain_stop")
            if Decimal(str(order["quantity"])) != Decimal(str(order["remaining"])):
                reasons.add("stop_partially_filled")
            if Decimal(str(order["remaining"])) != abs(qty):
                reasons.add("stop_remaining_not_exact_position_size")
        members: dict = {}
        for order in orders:
            if order.get("oca_group"):
                members.setdefault(order["oca_group"], []).append(order)
        for group in by_contract.values():
            stops = [o for o in group if o["order_type"] == "STP"]
            if len(stops) != 1 or len(group) > 2:
                reasons.add("not_exactly_one_stop_per_position")
            elif len(group) == 1:
                if stops[0].get("oca_group"):
                    reasons.add("linked_order_not_supported")
            elif not _is_reducing_pair(group, members):
                reasons.add("linked_order_not_supported")
        return {**result, "observation_passed": not reasons, "reasons": sorted(reasons)}
    except Exception:  # doubt is always refusal; no raw payload in output
        return {**result, "reasons": ["screen_internal_error"]}


def screen_pair(first: Any, second: Any, expected_account: str) -> dict:
    """Check two caller-supplied reads; caller must establish independent freshness/provenance."""
    a = screen(first, expected_account)
    b = screen(second, expected_account)
    reasons = set(a["reasons"]) | set(b["reasons"])
    if first is second:
        reasons.add("same_snapshot_object")
    if not a["observation_passed"] or not b["observation_passed"]:
        reasons.add("paired_screen_refused")
    if not a["fingerprint"] or a["fingerprint"] != b["fingerprint"]:
        reasons.add("snapshot_fingerprint_mismatch")
    return {**a, "observation_passed": not reasons, "cutover_authorized": False,
            "fingerprint": a["fingerprint"] if not reasons else None, "reasons": sorted(reasons)}
