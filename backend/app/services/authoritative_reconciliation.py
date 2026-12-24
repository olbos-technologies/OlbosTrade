"""Authoritative, strictly read-only broker reconciliation for a paper account.

WHAT "AUTHORITATIVE" MEANS. ``IBKRClient.get_positions`` reads ib_insync's local portfolio cache and filters asset types, and
``get_open_orders`` can fall back to a cache, so neither can prove what the account holds. This module judges ONE snapshot of the
WHOLE account — every position of every supported security type and every resting order — and returns ``authoritative: True``
only when every read positively completed, is well formed, and belongs to exactly the expected paper account on one unchanged
session. Anything else is ``authoritative: False`` with stable reasons and ``flat: None`` (unknown); doubt never becomes flat and
never becomes "protected".

IDENTITY. Positions and orders are matched by ACCOUNT and CONTRACT (the IBKR ``conId``, which must be present and positive),
never by ticker. Combination (BAG) orders and positions are unsupported and make the snapshot non-authoritative: their legs and
ratios are not reconstructed here, so no claim is made about them.

PROTECTION. A position is protected only by orders that are confirmed active and executable: status PreSubmitted or Submitted,
transmitted, unconditional, a stop-type order with a valid trigger, on the closing side, on the same account and contract, not a
child still waiting on a resting parent. Orders in one OCA group are mutually exclusive, so a group counts once (its largest
remaining quantity). Inactive, PendingCancel, pending-submit and unknown orders never count. Anything that can delay, expire, hide or
reroute a stop — a good-after time, any good-till date, a non-GTC/DAY time in force, a hidden or algorithmic order — is
UNCERTAIN protection and is not counted, as is a scheduled activation or stop time, a stop that mutates when triggered, a price offset and an allocation group. An OCA group that spans more than one contract is not credited to any of them.

PROTECTION IS NEVER "VERIFIED". Cover that is observed (an active, plain, unrestricted stop of sufficient quantity) is reported as
`cover_observed_unverified`, not as protection: the library cannot show whether a stop has a scheduled activation window or is
transmitted (`UNOBSERVABLE_ORDER_FIELDS`), so `full_protection_verified` is always False and `protection_limits` says why.
`unprotected_positions` lists positions whose OBSERVED cover is insufficient.

LIMITS. The two requests are sequential, not atomic. Two snapshots with equal fingerprints prove an unchanged account as
observed, not that nothing happened between them. A True ``flat`` means "this snapshot, at this time".

The module is pure (the broker call is injected, no database, no clock) and never raises on hostile input: any internal failure is
itself a non-authoritative verdict. It cannot write to the broker; a test scans it and the broker's read for any write call.
"""
from __future__ import annotations

import re
import hashlib
import json
import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Iterable, Optional

#: Active, executable resting statuses. Only these can protect anything.
ACTIVE_STATUSES = frozenset({"PreSubmitted", "Submitted"})
#: Resting but NOT confirmed active: they are exposure to account for, never protection.
OTHER_RESTING_STATUSES = frozenset({"PendingSubmit", "PendingCancel", "ApiPending", "Inactive"})
RESTING_STATUSES = ACTIVE_STATUSES | OTHER_RESTING_STATUSES
DONE_STATUSES = frozenset({"Filled", "Cancelled", "ApiCancelled"})
STOP_ORDER_TYPES = frozenset({"STP", "STP LMT", "TRAIL", "TRAIL LIMIT"})
SUPPORTED_SEC_TYPES = frozenset({"STK", "OPT", "FUT", "FOP", "IND", "CASH", "CRYPTO", "FUND", "CFD", "CMDTY", "WAR", "BOND"})
OPTION_SEC_TYPES = frozenset({"OPT", "FOP"})
_MAX_QTY = 1e12
_MAX_PRICE = 1e9


#: Order fields this application CANNOT observe on real traffic. ib_insync 0.9.86's decoder does not read `activeStartTime`,
#: `activeStopTime` or `transmit` from an incoming openOrder message (they exist only in its sending path), so on wire data they
#: always hold dataclass defaults. A stop can therefore never be shown to be free of a scheduled activation window or an
#: untransmitted state, and no verdict may call any stop verified protection. tests/test_authoritative_reconciliation.py pins the
#: decoder source so that an ib_insync upgrade which starts decoding them forces a review of this list.
UNOBSERVABLE_ORDER_FIELDS = ("active_start_time", "active_stop_time", "transmit")
PROTECTION_LIMITS = (
    "scheduled_activation_window_not_observable",
    "transmission_state_not_observable",
    "point_in_time_only",
)


@dataclass
class Verdict:
    authoritative: bool
    flat: Optional[bool]                       # True / False only when authoritative; None means unknown
    reasons: list[str] = field(default_factory=list)          # why it is NOT authoritative (stable codes)
    positions: int = 0
    resting_orders: int = 0
    unprotected_positions: list[dict] = field(default_factory=list)       # observed cover is insufficient
    cover_observed_unverified: list[dict] = field(default_factory=list)   # observed cover is sufficient, but NOT verified (see limits)
    orphan_orders: list[dict] = field(default_factory=list)   # resting orders on a contract with no position
    ignored_protective_orders: int = 0                        # stop-type orders that exist but are NOT counted as protection
    fingerprint: Optional[str] = None
    account_suffix: Optional[str] = None      # last four characters only

    def as_dict(self) -> dict:
        return {
            "authoritative": self.authoritative, "flat": self.flat, "reasons": list(self.reasons),
            "positions": self.positions, "resting_orders": self.resting_orders,
            "unprotected_positions": list(self.unprotected_positions), "cover_observed_unverified": list(self.cover_observed_unverified),
            "full_protection_verified": False, "protection_limits": list(PROTECTION_LIMITS),
            "unobservable_order_fields": list(UNOBSERVABLE_ORDER_FIELDS), "orphan_orders": list(self.orphan_orders),
            "ignored_protective_orders": self.ignored_protective_orders,
            "fingerprint": self.fingerprint, "account_suffix": self.account_suffix,
            "scope": "whole_account_supported_security_types_fresh_sequential_read_this_snapshot_only",
        }


# ── field validators (never raise) ──────────────────────────────────────────

def _is_int(v: Any, lo: int = 0) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= 2**53


def _num(v: Any, lo: float = -_MAX_QTY, hi: float = _MAX_QTY) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and lo <= f <= hi else None


def _text(v: Any, n: int = 64) -> Optional[str]:
    return v if isinstance(v, str) and v.strip() and v == v.strip() and len(v) <= n and v.isprintable() else None


def _opt_text(v: Any, n: int = 64) -> bool:
    return v is None or (isinstance(v, str) and len(v) <= n and v.isprintable())


# IBKR paper accounts are "DU" and digits, some with one more capital letter in between. A live account ("U...") never matches.
_PAPER_ACCOUNT = re.compile(r"DU[A-Z]?[0-9]+")


def is_paper_account(account: Any) -> bool:
    return isinstance(account, str) and _PAPER_ACCOUNT.fullmatch(account) is not None


def _contract_problem(row: dict) -> Optional[str]:
    sec = row.get("sec_type")
    if not (_text(row.get("symbol")) and _text(sec)):
        return "malformed_contract"
    if sec == "BAG":
        return "unsupported_combination_contract"
    if sec not in SUPPORTED_SEC_TYPES:
        return "unsupported_security_type"
    if not _is_int(row.get("con_id"), 1):
        return "malformed_contract"
    if sec in OPTION_SEC_TYPES:
        expiry = row.get("expiry")
        if not (isinstance(expiry, str) and len(expiry) in (6, 8) and expiry.isascii() and expiry.isdigit()
                and _num(row.get("strike"), 0.0, _MAX_PRICE) is not None and row.get("right") in ("C", "P", "CALL", "PUT")):
            return "malformed_option_contract"
    return None


def _position_problem(row: Any, account: str) -> Optional[str]:
    if not isinstance(row, dict):
        return "malformed_position_row"
    if row.get("account") != account:
        return "position_belongs_to_another_or_unknown_account" if _text(row.get("account")) else "malformed_position_row"
    problem = _contract_problem(row)
    if problem:
        return problem
    if _num(row.get("quantity")) is None or _num(row.get("avg_cost"), 0.0, _MAX_PRICE) is None:
        return "malformed_position_row"
    return None


def _price_ok(v: Any) -> bool:
    return v is None or _num(v, 0.0, _MAX_PRICE) is not None


def _order_problem(row: Any, account: str) -> Optional[str]:
    if not isinstance(row, dict):
        return "malformed_order_row"
    if row.get("account") != account:
        return "order_belongs_to_another_or_unknown_account"
    problem = _contract_problem(row)
    if problem:
        return problem
    qty, rem = _num(row.get("quantity"), 0.0), _num(row.get("remaining"), 0.0)
    ok = (row.get("action") in ("BUY", "SELL") and _text(row.get("order_type"), 24) and qty is not None and rem is not None
          and rem <= qty and _price_ok(row.get("limit_price")) and _price_ok(row.get("stop_price"))
          and isinstance(row.get("status"), str) and (_is_int(row.get("order_id"), 1) or _is_int(row.get("perm_id"), 1))
          and (row.get("order_id") is None or _is_int(row.get("order_id"), 0)) and (row.get("perm_id") is None or _is_int(row.get("perm_id"), 0))
          and (row.get("parent_id") is None or _is_int(row.get("parent_id"), 1)) and _opt_text(row.get("oca_group"))
          and (row.get("oca_type") is None or _is_int(row.get("oca_type"), 0)) and _opt_text(row.get("tif"), 16)
          and isinstance(row.get("transmit"), bool) and _is_int(row.get("conditions_count"), 0)
          and _opt_text(row.get("good_after_time"), 32) and _opt_text(row.get("good_till_date"), 32) and _opt_text(row.get("algo_strategy"))
          and isinstance(row.get("outside_rth"), bool) and isinstance(row.get("hidden"), bool)
          and _opt_text(row.get("why_held"), 256) and _price_ok(row.get("trail_stop_price")) and _price_ok(row.get("trailing_percent"))
          and _opt_text(row.get("active_start_time"), 48) and _opt_text(row.get("active_stop_time"), 48)
          and _opt_text(row.get("adjusted_order_type"), 24) and _price_ok(row.get("trigger_price")) and _price_ok(row.get("adjusted_stop_price"))
          and _price_ok(row.get("lmt_price_offset")) and (row.get("trigger_method") is None or _is_int(row.get("trigger_method"), 0))
          and _opt_text(row.get("fa_group")) and _opt_text(row.get("fa_profile")))
    if not ok:
        return "malformed_order_row"
    if row["status"] not in RESTING_STATUSES | DONE_STATUSES:
        return "unknown_order_status"
    return None


def validate_snapshot(snap: Any, expected_account: str) -> list[str]:
    """Blocking reasons. Empty means the snapshot may be treated as authoritative."""
    if not is_paper_account(expected_account):
        return ["expected_account_not_a_paper_account"]
    if not isinstance(snap, dict):
        return ["snapshot_not_a_mapping"]
    reasons: list[str] = []
    expected = (expected_account,)
    if snap.get("connected") is not True or snap.get("connected_after") is not True:
        reasons.append("broker_session_not_connected")
    for key in ("managed_accounts", "managed_accounts_after"):
        accounts = snap.get(key)
        if not (isinstance(accounts, (list, tuple)) and tuple(accounts) == expected):
            reasons.append("managed_accounts_do_not_equal_the_expected_single_account")
    if snap.get("session_changed") is not False:
        reasons.append("session_changed_or_unverified_during_capture")
    if snap.get("positions_source") != "refreshed":
        reasons.append("positions_not_positively_read")
    if snap.get("orders_source") != "refreshed":
        reasons.append("orders_not_positively_read")
    positions, orders = snap.get("positions"), snap.get("orders")
    if not isinstance(positions, list):
        reasons.append("positions_missing_or_not_a_list")
        positions = []
    if not isinstance(orders, list):
        reasons.append("orders_missing_or_not_a_list")
        orders = []
    row_problem = False
    for row in positions:
        problem = _position_problem(row, expected_account)
        if problem:
            reasons.append(problem)
            row_problem = True
            break
    for row in orders:
        problem = _order_problem(row, expected_account)
        if problem:
            reasons.append(problem)
            row_problem = True
            break
    if not row_problem:
        seen_pos: set = set()
        for row in positions:
            key = (row["account"], row["con_id"])
            if key in seen_pos:                                     # includes zero-quantity duplicates: contradictory identity
                reasons.append("duplicate_position_identity")
                break
            seen_pos.add(key)
        seen_order: set = set()
        seen_perm: set = set()
        for row in orders:
            oid, pid = row.get("order_id"), row.get("perm_id")
            if (oid is not None and oid in seen_order) or (pid is not None and pid in seen_perm):
                reasons.append("duplicate_order_identity")
                break
            if oid is not None:
                seen_order.add(oid)
            if pid is not None:
                seen_perm.add(pid)
    return sorted(set(reasons))


# ── judgement ───────────────────────────────────────────────────────────────

def _is_resting(row: dict) -> bool:
    return row["status"] in RESTING_STATUSES


def _stop_valid(order: dict) -> bool:
    price = _num(order.get("stop_price"), 0.0, _MAX_PRICE)
    # Only plain stops are supported as proof of protection. Limit and
    # trailing orders remain visible exposure until separately verified.
    # Seen on real orders (2026-12-23): IBKR reports why_held "trigger" on a stop simply waiting for its price, and echoes a
    # trail_stop_price on a plain STP, whose type alone decides that it does not trail. Any other hold reason still refuses.
    return (order.get("order_type") == "STP" and price is not None and price > 0.0
            and order.get("why_held") in ("", "trigger") and order.get("trailing_percent") is None)


_SAFE_TIF = frozenset({"GTC", "DAY"})


def _unrestricted(order: dict) -> bool:
    """No execution restriction that could delay, expire, hide or reroute the stop. Unknown means NOT unrestricted."""
    return (not order.get("good_after_time") and not order.get("good_till_date") and not order.get("algo_strategy")
            and order.get("hidden") is False and order.get("tif") in _SAFE_TIF
            # a scheduled window, a stop that mutates into another order type when triggered, a non-default trigger method,
            # a price offset or an allocation group: the cover may not exist when it is needed
            and not order.get("active_start_time") and not order.get("active_stop_time") and not order.get("adjusted_order_type")
            and order.get("trigger_price") is None and order.get("adjusted_stop_price") is None and order.get("lmt_price_offset") is None
            and order.get("trigger_method") in (None, 0) and not order.get("fa_group") and not order.get("fa_profile"))


def _counts_as_protection(order: dict, resting_order_ids: set) -> bool:
    if order["status"] not in ACTIVE_STATUSES or order["order_type"] not in STOP_ORDER_TYPES:
        return False
    # `transmit` is deliberately not a criterion: ib_insync never decodes it from the wire, so it is always the default True.
    if order["conditions_count"] != 0 or not _stop_valid(order) or not _unrestricted(order):
        return False
    parent = order.get("parent_id")
    return not (parent is not None and parent in resting_order_ids)     # a child waits for its parent to fill


def _oca_contracts(resting: list[dict]) -> dict:
    """OCA group -> the set of (account, contract) its resting members belong to."""
    groups: dict = {}
    for o in resting:
        if o.get("oca_group"):
            groups.setdefault(o["oca_group"], set()).add((o["account"], o["con_id"]))
    return groups


def _cover(position: dict, resting: list[dict], resting_order_ids: set) -> tuple[float, int]:
    """(confirmed protective quantity, number of stop-type orders on this contract that were NOT counted)."""
    qty = float(position["quantity"])
    spanning = {g for g, members in _oca_contracts(resting).items() if len(members) > 1}
    close_side = "SELL" if qty > 0 else "BUY"
    ungrouped, groups, ignored = 0.0, {}, 0
    for o in resting:
        if o["account"] != position["account"] or o["con_id"] != position["con_id"] or o["order_type"] not in STOP_ORDER_TYPES:
            continue
        if o["action"] != close_side or not _counts_as_protection(o, resting_order_ids) or o.get("oca_group") in spanning:
            ignored += 1                                          # a group spanning contracts is exclusive ACROSS them: credit none
            continue
        remaining = float(o["remaining"])
        group = o.get("oca_group")
        if group:
            groups[group] = max(groups.get(group, 0.0), remaining)      # OCA members are mutually exclusive: count once
        else:
            ungrouped += remaining
    return ungrouped + sum(groups.values()), ignored


def _dec(v: Any) -> str:
    return "" if v is None else format(Decimal(str(v)).normalize(), "f")


def fingerprint(snap: dict, expected_account: str) -> str:
    """Digest of everything safety-relevant about the account, bound to the account. Exact decimals, no rounding. Only call on
    a validated snapshot."""
    pos = sorted(
        (r["account"], r["sec_type"], r["symbol"], r["con_id"], r.get("expiry") or "", _dec(r.get("strike")), r.get("right") or "",
         _dec(r["quantity"]), _dec(r["avg_cost"]))
        for r in snap["positions"] if float(r["quantity"]) != 0.0)
    orders = sorted(
        (r["account"], r["sec_type"], r["symbol"], r["con_id"], r["action"], r["order_type"], _dec(r["quantity"]), _dec(r["remaining"]),
         _dec(r.get("limit_price")), _dec(r.get("stop_price")), r["status"], r.get("order_id") or 0, r.get("perm_id") or 0,
         r.get("parent_id") or 0, r.get("oca_group") or "", r.get("oca_type") if r.get("oca_type") is not None else -1,
         r.get("tif") or "", r["transmit"], r["conditions_count"], r.get("good_after_time") or "", r.get("good_till_date") or "",
         r["outside_rth"], r["hidden"], r.get("algo_strategy") or "", _dec(r.get("trail_stop_price")), _dec(r.get("trailing_percent")), r.get("why_held"),
         r.get("active_start_time") or "", r.get("active_stop_time") or "", r.get("adjusted_order_type") or "", _dec(r.get("trigger_price")),
         _dec(r.get("adjusted_stop_price")), r.get("trigger_method") if r.get("trigger_method") is not None else -1,
         _dec(r.get("lmt_price_offset")), r.get("fa_group") or "", r.get("fa_profile") or "")
        for r in snap["orders"] if r["status"] in RESTING_STATUSES)
    blob = json.dumps({"account": expected_account, "positions": pos, "orders": orders}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def assess(snap: Any, expected_account: str) -> Verdict:
    """Pure judgement of one snapshot. Never raises: an internal failure is a non-authoritative verdict."""
    suffix = expected_account[-4:] if isinstance(expected_account, str) else None
    try:
        reasons = validate_snapshot(snap, expected_account)
        if reasons:
            return Verdict(authoritative=False, flat=None, reasons=reasons, account_suffix=suffix)
        positions = [r for r in snap["positions"] if float(r["quantity"]) != 0.0]
        resting = [r for r in snap["orders"] if _is_resting(r)]
        resting_order_ids = {r["order_id"] for r in resting if r.get("order_id") is not None}
        unprotected, observed, ignored_total = [], [], 0
        for p in positions:
            covered, ignored = _cover(p, resting, resting_order_ids)
            ignored_total += ignored
            row = {"symbol": p["symbol"], "sec_type": p["sec_type"], "quantity": float(p["quantity"]),
                   "covered_quantity": covered, "uncounted_stop_orders": ignored}
            (unprotected if covered + 1e-9 < abs(float(p["quantity"])) else observed).append(row)
        held = {(p["account"], p["con_id"]) for p in positions}
        orphans = [{"symbol": o["symbol"], "sec_type": o["sec_type"], "action": o["action"], "order_type": o["order_type"],
                    "remaining": float(o["remaining"]), "status": o["status"]}
                   for o in resting if (o["account"], o["con_id"]) not in held]
        return Verdict(authoritative=True, flat=not positions and not resting, positions=len(positions), resting_orders=len(resting),
                       unprotected_positions=unprotected, cover_observed_unverified=observed, orphan_orders=orphans, ignored_protective_orders=ignored_total,
                       fingerprint=fingerprint(snap, expected_account), account_suffix=suffix)
    except Exception as exc:                                    # noqa: BLE001 - defence in depth: doubt is never flat
        return Verdict(authoritative=False, flat=None, reasons=[f"internal_error:{type(exc).__name__}"], account_suffix=suffix)


def snapshots_match(a: Verdict, b: Verdict) -> bool:
    """Both authoritative with equal fingerprints: the account was UNCHANGED AS OBSERVED at the two reads. It does not prove that
    nothing happened in between."""
    return bool(a.authoritative and b.authoritative and a.fingerprint and a.fingerprint == b.fingerprint)


def compare_with_ledger(verdict: Verdict, snap: dict, ledger_open: Iterable[dict], expected_account: str) -> dict:
    """Diagnostic comparison of open ledger rows against the broker's positions, by ACCOUNT and CONTRACT. A ledger row must carry
    ``account``, ``con_id`` and ``quantity``; a row that cannot be matched exactly makes the comparison impossible rather than
    approximate. Meaningful only for an authoritative snapshot."""
    if not verdict.authoritative:
        return {"compared": False, "reason": "snapshot_not_authoritative"}
    try:
        broker: dict = {}
        for p in snap["positions"]:
            if float(p["quantity"]) != 0.0:
                key = (p["account"], p["con_id"])
                broker[key] = broker.get(key, 0.0) + float(p["quantity"])
        ledger: dict = {}
        for r in ledger_open:
            if not (isinstance(r, dict) and r.get("account") == expected_account and _is_int(r.get("con_id"), 1)
                    and _num(r.get("quantity")) is not None):
                return {"compared": False, "reason": "ledger_identity_insufficient"}
            key = (r["account"], r["con_id"])
            ledger[key] = ledger.get(key, 0.0) + float(r["quantity"])
    except Exception:                                           # noqa: BLE001
        return {"compared": False, "reason": "ledger_identity_insufficient"}
    return {
        "compared": True,
        "in_broker_not_in_ledger": sorted(k[1] for k in broker if k not in ledger),
        "in_ledger_not_at_broker": sorted(k[1] for k in ledger if k not in broker),
        "quantity_mismatch": sorted(k[1] for k in broker if k in ledger and abs(broker[k] - ledger[k]) > 1e-9),
    }


async def take_and_assess(broker: Any, expected_account: str) -> tuple[Verdict, Optional[dict]]:
    """Ask the broker for a snapshot and judge it. A broker without the read, or one that raises, is non-authoritative with a
    stable reason: never an exception to the caller, never flat."""
    suffix = expected_account[-4:] if isinstance(expected_account, str) else None
    reader = getattr(broker, "read_account_snapshot", None)
    if reader is None:
        return Verdict(False, None, ["broker_has_no_authoritative_snapshot_read"], account_suffix=suffix), None
    try:
        snap = await reader()
    except Exception as exc:                                   # noqa: BLE001 - the type name is the only thing reported
        return Verdict(False, None, [f"snapshot_read_failed:{type(exc).__name__}"], account_suffix=suffix), None
    return assess(snap, expected_account), snap if isinstance(snap, dict) else None
