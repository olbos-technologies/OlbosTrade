"""Authoritative, strictly read-only broker reconciliation for a paper account.

WHAT "AUTHORITATIVE" MEANS HERE. ``IBKRClient.get_positions`` reads ib_insync's local portfolio cache and filters asset
types, and ``get_open_orders`` can fall back to a cache, so neither can prove what the account holds. This module takes ONE
freshly requested snapshot of the WHOLE account — every position of every security type and every resting order — and
returns ``authoritative: True`` only when every read succeeded, was fresh, is well formed, and belongs to exactly the
expected paper account. Anything else is ``authoritative: False`` with the reasons, and ``flat`` is then UNKNOWN (None),
never True. It never mutates the broker (a test scans this module and the broker's snapshot method for any write call),
needs no write permission, and uses only message ids on the read allowlist (a test proves it).

A True ``flat`` still means "this snapshot, at this time"; it cannot prove the account stays flat. Comparing successive
snapshots (``fingerprint`` / ``snapshots_match``) is how a freeze is verified.

The module is pure: the broker call is injected, there is no database access, and no clock is read except the timestamp
the caller may pass. That keeps every branch testable without a broker.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

#: IBKR order statuses this module understands. Anything else makes the snapshot non-authoritative: an unknown status could
#: be a resting order, so it must not be silently counted as resolved.
RESTING_STATUSES = frozenset({"PreSubmitted", "Submitted", "PendingSubmit", "PendingCancel", "ApiPending", "Inactive"})
DONE_STATUSES = frozenset({"Filled", "Cancelled", "ApiCancelled"})
PROTECTIVE_ORDER_TYPES = frozenset({"STP", "STP LMT", "TRAIL", "TRAIL LIMIT"})
_MAX_QTY = 1e12


@dataclass
class Verdict:
    authoritative: bool
    flat: Optional[bool]                       # True / False only when authoritative; None means unknown
    reasons: list[str] = field(default_factory=list)          # why it is NOT authoritative (stable codes)
    positions: int = 0
    resting_orders: int = 0
    unprotected_positions: list[dict] = field(default_factory=list)
    orphan_orders: list[dict] = field(default_factory=list)   # resting orders for a symbol with no position
    fingerprint: Optional[str] = None
    account_suffix: Optional[str] = None      # last four characters only

    def as_dict(self) -> dict:
        return {
            "authoritative": self.authoritative, "flat": self.flat, "reasons": list(self.reasons),
            "positions": self.positions, "resting_orders": self.resting_orders,
            "unprotected_positions": list(self.unprotected_positions), "orphan_orders": list(self.orphan_orders),
            "fingerprint": self.fingerprint, "account_suffix": self.account_suffix,
            "scope": "whole_account_all_security_types_fresh_read_this_snapshot_only",
        }


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and abs(f) <= _MAX_QTY else None


def _text(v: Any) -> Optional[str]:
    return v if isinstance(v, str) and v.strip() and len(v) <= 64 else None


def is_paper_account(account: Any) -> bool:
    return isinstance(account, str) and len(account) >= 3 and account.startswith("DU") and account[2:].isdigit()


def validate_snapshot(snap: Any, expected_account: str) -> list[str]:
    """Blocking reasons. Empty means the snapshot may be treated as authoritative."""
    reasons: list[str] = []
    if not is_paper_account(expected_account):
        return ["expected_account_not_a_paper_account"]
    if not isinstance(snap, dict):
        return ["snapshot_not_a_mapping"]
    if snap.get("connected") is not True:
        reasons.append("broker_session_not_connected")
    accounts = snap.get("managed_accounts")
    if not (isinstance(accounts, (list, tuple)) and tuple(accounts) == (expected_account,)):
        reasons.append("managed_accounts_do_not_equal_the_expected_single_account")
    if snap.get("positions_source") != "refreshed":
        reasons.append("positions_not_freshly_read")
    if snap.get("orders_source") != "refreshed":
        reasons.append("orders_not_freshly_read")
    positions, orders = snap.get("positions"), snap.get("orders")
    if not isinstance(positions, list):
        reasons.append("positions_missing_or_not_a_list")
        positions = []
    if not isinstance(orders, list):
        reasons.append("orders_missing_or_not_a_list")
        orders = []
    for row in positions:
        if not (isinstance(row, dict) and _text(row.get("symbol")) and _text(row.get("sec_type"))
                and _num(row.get("quantity")) is not None and isinstance(row.get("account"), str)):
            reasons.append("malformed_position_row")
            break
    else:
        if any(row["account"] != expected_account for row in positions):
            reasons.append("position_belongs_to_another_account")
    seen_ids: set = set()
    for row in orders:
        ok = (isinstance(row, dict) and _text(row.get("symbol")) and _text(row.get("sec_type"))
              and _text(row.get("action")) in ("BUY", "SELL") and _text(row.get("order_type"))
              and _num(row.get("quantity")) is not None and _num(row.get("remaining")) is not None
              and isinstance(row.get("status"), str))
        if not ok:
            reasons.append("malformed_order_row")
            break
        if row["status"] not in RESTING_STATUSES | DONE_STATUSES:
            reasons.append("unknown_order_status")
            break
        if row.get("account") not in (None, "", expected_account):
            reasons.append("order_belongs_to_another_account")
            break
        key = (row.get("order_id"), row.get("perm_id"))
        if key != (None, None) and key in seen_ids:
            reasons.append("duplicate_order_identity")
            break
        seen_ids.add(key)
    return sorted(set(reasons))


def _is_resting(row: dict) -> bool:
    return row["status"] in RESTING_STATUSES


def _covering_quantity(position: dict, orders: Iterable[dict]) -> float:
    """Remaining quantity of resting protective orders on the opposite side of this position."""
    qty = float(position["quantity"])
    close_side = "SELL" if qty > 0 else "BUY"
    total = 0.0
    for o in orders:
        if (_is_resting(o) and o["action"] == close_side and o["order_type"] in PROTECTIVE_ORDER_TYPES
                and o["symbol"] == position["symbol"] and o["sec_type"] == position["sec_type"]):
            total += float(o["remaining"])
    return total


def fingerprint(snap: dict) -> str:
    """Stable digest of what the account holds and has resting. Excludes timestamps and anything that changes between two
    identical reads, so equal fingerprints mean an unchanged account."""
    pos = sorted((r["sec_type"], r["symbol"], r.get("con_id") or 0, float(r["quantity"]), round(float(r.get("avg_cost") or 0), 6))
                 for r in snap.get("positions", []) if _num(r.get("quantity")) not in (None, 0.0))
    orders = sorted((r["sec_type"], r["symbol"], r["action"], r["order_type"], float(r["quantity"]), float(r["remaining"]),
                     r.get("limit_price") or 0.0, r.get("stop_price") or 0.0, r["status"], r.get("order_id") or 0, r.get("perm_id") or 0)
                    for r in snap.get("orders", []) if r["status"] in RESTING_STATUSES)
    blob = json.dumps({"positions": pos, "orders": orders}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def assess(snap: Any, expected_account: str) -> Verdict:
    """Pure judgement of one snapshot. Never raises on hostile input."""
    reasons = validate_snapshot(snap, expected_account)
    suffix = expected_account[-4:] if isinstance(expected_account, str) else None
    if reasons:
        return Verdict(authoritative=False, flat=None, reasons=reasons, account_suffix=suffix)
    positions = [r for r in snap["positions"] if _num(r["quantity"]) != 0.0]
    resting = [r for r in snap["orders"] if _is_resting(r)]
    unprotected = [
        {"symbol": p["symbol"], "sec_type": p["sec_type"], "quantity": float(p["quantity"]),
         "covered_quantity": _covering_quantity(p, resting)}
        for p in positions if _covering_quantity(p, resting) + 1e-9 < abs(float(p["quantity"]))
    ]
    held = {(p["sec_type"], p["symbol"]) for p in positions}
    # An order that CLOSES nothing: its symbol has no position. (An entry order for a flat symbol is also listed — it is
    # exactly the kind of resting order a freeze check must see.)
    orphans = [{"symbol": o["symbol"], "sec_type": o["sec_type"], "action": o["action"], "order_type": o["order_type"],
                "remaining": float(o["remaining"]), "status": o["status"]}
               for o in resting if (o["sec_type"], o["symbol"]) not in held]
    return Verdict(
        authoritative=True, flat=not positions and not resting, positions=len(positions), resting_orders=len(resting),
        unprotected_positions=unprotected, orphan_orders=orphans, fingerprint=fingerprint(snap), account_suffix=suffix,
    )


def snapshots_match(a: Verdict, b: Verdict) -> bool:
    """Two snapshots prove an unchanged account only if BOTH are authoritative and their fingerprints are equal."""
    return bool(a.authoritative and b.authoritative and a.fingerprint and a.fingerprint == b.fingerprint)


def compare_with_ledger(verdict: Verdict, snap: dict, ledger_open: Iterable[dict]) -> dict:
    """Optional diagnostic: open ledger rows (``{"symbol", "quantity"}``) against the broker's positions. Only meaningful for
    an authoritative snapshot; otherwise nothing is concluded."""
    if not verdict.authoritative:
        return {"compared": False, "reason": "snapshot_not_authoritative"}
    broker = {}
    for p in snap["positions"]:
        if _num(p["quantity"]) != 0.0:
            broker[p["symbol"]] = broker.get(p["symbol"], 0.0) + float(p["quantity"])
    ledger: dict = {}
    for r in ledger_open:
        sym, q = _text(r.get("symbol")) if isinstance(r, dict) else None, _num(r.get("quantity")) if isinstance(r, dict) else None
        if sym is None or q is None:
            return {"compared": False, "reason": "malformed_ledger_row"}
        ledger[sym] = ledger.get(sym, 0.0) + q
    return {
        "compared": True,
        "in_broker_not_in_ledger": sorted(s for s in broker if s not in ledger),
        "in_ledger_not_at_broker": sorted(s for s in ledger if s not in broker),
        "quantity_mismatch": sorted(s for s in broker if s in ledger and abs(broker[s] - ledger[s]) > 1e-9),
    }


async def take_and_assess(broker: Any, expected_account: str) -> tuple[Verdict, Optional[dict]]:
    """Ask the broker for a fresh snapshot and judge it. A broker without the read, or one that raises, is
    non-authoritative with a stable reason: never an exception to the caller, never flat."""
    reader = getattr(broker, "read_account_snapshot", None)
    if reader is None:
        return Verdict(False, None, ["broker_has_no_authoritative_snapshot_read"],
                       account_suffix=expected_account[-4:] if isinstance(expected_account, str) else None), None
    try:
        snap = await reader()
    except Exception as exc:                                   # noqa: BLE001 - the type name is the only thing reported
        return Verdict(False, None, [f"snapshot_read_failed:{type(exc).__name__}"],
                       account_suffix=expected_account[-4:] if isinstance(expected_account, str) else None), None
    return assess(snap, expected_account), snap if isinstance(snap, dict) else None
