"""Authoritative, strictly read-only reconciliation (services/authoritative_reconciliation.py + IBKRClient.read_account_snapshot
+ POST /api/risk/reconciliation/authoritative).

The invariant: ``flat`` is True only for a positively read, complete, well-formed snapshot of exactly the expected paper account
on one unchanged session that holds nothing and has nothing resting; every doubt is ``authoritative: False, flat: None`` with a
stable reason; protection is credited only to confirmed active executable stops on the same account AND contract; and nothing
here can write to the broker.
"""
from __future__ import annotations

import json
import ast
import asyncio
import copy
import pathlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.broker import write_guard as wg
from app.services import authoritative_reconciliation as ar

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
ACCT, OTHER = "DU1234567", "DU7654321"


def pos(symbol="AAA", qty=100.0, sec="STK", con_id=1, account=ACCT, **kw):
    row = {"account": account, "symbol": symbol, "sec_type": sec, "con_id": con_id, "expiry": None, "strike": None, "right": None,
           "quantity": qty, "avg_cost": kw.pop("avg_cost", 10.0)}
    if sec in ("OPT", "FOP"):
        row.update(expiry=kw.pop("expiry", "20270115"), strike=kw.pop("strike", 100.0), right=kw.pop("right", "C"))
    row.update(kw)
    return row


def order(symbol="AAA", action="SELL", otype="STP", qty=100.0, remaining=None, status="Submitted", con_id=1, sec="STK", **kw):
    row = {"order_id": kw.pop("order_id", 1), "perm_id": kw.pop("perm_id", 11), "parent_id": None, "account": ACCT,
           "symbol": symbol, "sec_type": sec, "con_id": con_id, "expiry": None, "strike": None, "right": None,
           "action": action, "order_type": otype, "quantity": qty, "remaining": qty if remaining is None else remaining,
           "limit_price": None, "stop_price": 9.0, "status": status, "tif": "GTC", "oca_group": None, "oca_type": None,
           "transmit": True, "conditions_count": 0, "good_after_time": None, "good_till_date": None, "outside_rth": False,
           "hidden": False, "why_held": "", "algo_strategy": None, "trail_stop_price": None, "trailing_percent": None,
           "active_start_time": None, "active_stop_time": None, "adjusted_order_type": None, "trigger_price": None,
           "adjusted_stop_price": None, "trigger_method": 0, "lmt_price_offset": None, "fa_group": None, "fa_profile": None}
    if sec in ("OPT", "FOP"):
        row.update(expiry="20270115", strike=100.0, right="C")
    row.update(kw)
    return row


def snap(positions=(), orders=(), **over):
    s = {"connected": True, "connected_after": True, "managed_accounts": [ACCT], "managed_accounts_after": [ACCT],
         "session_changed": False, "positions_source": "refreshed", "orders_source": "refreshed",
         "positions": list(positions), "orders": list(orders)}
    s.update(over)
    return s


def unprotected(positions, orders):
    v = ar.assess(snap(positions, orders), ACCT)
    assert v.authoritative, v.reasons
    return v.unprotected_positions


# ── a good snapshot ─────────────────────────────────────────────────────────

def test_an_empty_positively_read_snapshot_of_the_expected_account_is_authoritative_and_flat():
    v = ar.assess(snap(), ACCT)
    assert v.authoritative and v.flat is True and v.reasons == [] and v.positions == 0 and v.resting_orders == 0
    assert v.account_suffix == "4567" and v.fingerprint


def test_a_position_is_not_flat_and_an_unstopped_one_is_listed():
    v = ar.assess(snap([pos()], []), ACCT)
    assert v.authoritative and v.flat is False
    assert v.unprotected_positions == [{"symbol": "AAA", "sec_type": "STK", "quantity": 100.0, "covered_quantity": 0.0,
                                        "uncounted_stop_orders": 0}]


def test_zero_quantity_position_rows_do_not_count_as_holdings():
    v = ar.assess(snap([pos(qty=0.0)], []), ACCT)
    assert v.flat is True and v.positions == 0


def test_orders_with_no_position_are_orphans_and_done_orders_are_not_counted():
    v = ar.assess(snap([], [order("ORPH", con_id=9), order("DONE", status="Filled", order_id=2, perm_id=2, con_id=8)]), ACCT)
    assert v.authoritative and v.flat is False and v.resting_orders == 1
    assert [o["symbol"] for o in v.orphan_orders] == ["ORPH"]
    done = [order(status="Cancelled"), order(status="ApiCancelled", order_id=3, perm_id=3)]
    assert ar.assess(snap([], done), ACCT).flat is True


@pytest.mark.parametrize("status", ["Inactive", "PendingCancel", "PreSubmitted", "PendingSubmit", "ApiPending", "Submitted"])
def test_every_non_done_status_is_resting_exposure(status):
    v = ar.assess(snap([], [order(status=status)]), ACCT)
    assert v.flat is False and v.resting_orders == 1


# ── protective matching: account AND contract, confirmed active only ────────

def test_a_confirmed_stop_on_the_same_contract_protects_long_and_short():
    assert unprotected([pos(qty=100)], [order(action="SELL", otype="STP")]) == []
    assert unprotected([pos(qty=-50)], [order(action="BUY", otype="STP", qty=50)]) == []


@pytest.mark.parametrize("change", [
    {"order_type": "STP LMT"}, {"order_type": "TRAIL"}, {"order_type": "TRAIL LIMIT"},
    {"why_held": "locate"}, {"why_held": None}, {"why_held": "child,trigger"}, {"trailing_percent": 1.0},
])
def test_unverified_protection_remains_visible_but_never_covers(change):
    v = ar.assess(snap([pos()], [order(**change)]), ACCT)
    assert v.authoritative and v.resting_orders == 1
    assert v.unprotected_positions[0]["covered_quantity"] == 0
    assert v.fingerprint != ar.assess(snap([pos()], [order()]), ACCT).fingerprint


RESTRICTED = [
    {"active_start_time": "20271231 09:30:00 US/Eastern"}, {"active_stop_time": "20200101 09:30:00 US/Eastern"},
    {"adjusted_order_type": "LMT"}, {"adjusted_order_type": "TRAIL"}, {"trigger_price": 9.5}, {"adjusted_stop_price": 9.4},
    {"lmt_price_offset": 0.1}, {"trigger_method": 2}, {"trigger_method": 8}, {"fa_group": "g"}, {"fa_profile": "p"},
]


@pytest.mark.parametrize("change", RESTRICTED, ids=lambda c: next(iter(c)) + "=" + str(next(iter(c.values()))))
def test_a_stop_with_a_scheduled_window_a_mutation_a_trigger_method_or_an_allocation_never_covers(change):
    v = ar.assess(snap([pos()], [order(**change)]), ACCT)
    assert v.authoritative and v.unprotected_positions[0]["covered_quantity"] == 0.0 and v.unprotected_positions[0]["uncounted_stop_orders"] == 1
    assert v.fingerprint != ar.assess(snap([pos()], [order()]), ACCT).fingerprint


def test_the_transmit_flag_is_not_a_protection_criterion_because_the_wire_never_carries_it():
    assert unprotected([pos()], [order(transmit=False)]) == [] and unprotected([pos()], [order(transmit=True)]) == []


def test_the_decoder_pin_ib_insync_does_not_decode_the_three_unobservable_fields_from_an_incoming_order():
    """If this fails, ib_insync started decoding one of them: review UNOBSERVABLE_ORDER_FIELDS and the adapter before changing it."""
    import importlib.metadata as md
    import inspect
    import ib_insync.decoder as dec
    assert md.version("ib_insync") == "0.9.86"
    src = inspect.getsource(dec.Decoder.openOrder)
    for name in ("activeStartTime", "activeStopTime", "transmit"):
        assert f"o.{name}" not in src, name
    for name in ("tif", "goodAfterTime", "goodTillDate", "hidden", "adjustedOrderType", "triggerMethod", "faGroup", "ocaGroup"):
        assert f"o.{name}" in src, name                      # the fields the protection rules DO rely on really are decoded
    import ib_insync.client as cl
    send = inspect.getsource(cl.Client.placeOrder)
    assert "activeStartTime" in send and "activeStopTime" in send    # they exist only in the sending path


def test_no_verdict_ever_claims_verified_protection_and_observed_cover_is_reported_separately():
    v = ar.assess(snap([pos(qty=100), pos("BBB", 50, con_id=2)], [order(qty=100)]), ACCT)
    assert [c["symbol"] for c in v.cover_observed_unverified] == ["AAA"] and [u["symbol"] for u in v.unprotected_positions] == ["BBB"]
    d = v.as_dict()
    assert d["full_protection_verified"] is False
    assert set(d["unobservable_order_fields"]) == {"active_start_time", "active_stop_time", "transmit"} == set(ar.UNOBSERVABLE_ORDER_FIELDS)
    assert {"scheduled_activation_window_not_observable", "transmission_state_not_observable", "point_in_time_only"} <= set(d["protection_limits"])
    assert ar.assess(snap(), ACCT).as_dict()["full_protection_verified"] is False                 # even an empty, flat account
    assert ar.assess(snap(connected=False), ACCT).as_dict()["full_protection_verified"] is False   # and a non-authoritative one


def test_a_stop_carrying_a_scheduled_window_that_the_wire_cannot_show_is_only_ever_observed_cover():
    """With ib_insync's decoder the window fields arrive as defaults: the stop looks plain. The verdict must not call that protection."""
    v = _assess_real()                                                                           # real Order object, default fields
    assert v.authoritative and v.unprotected_positions == [] and len(v.cover_observed_unverified) == 1
    assert v.as_dict()["full_protection_verified"] is False


def test_a_default_trigger_method_none_or_zero_still_covers():
    assert unprotected([pos()], [order(trigger_method=0)]) == [] and unprotected([pos()], [order(trigger_method=None)]) == []


@pytest.mark.parametrize("name,row", [
    ("active start a list", {"active_start_time": ["x"]}), ("active stop too long", {"active_stop_time": "x" * 49}),
    ("adjusted type a number", {"adjusted_order_type": 5}), ("trigger price nan", {"trigger_price": float("nan")}),
    ("adjusted stop negative", {"adjusted_stop_price": -1.0}), ("offset string", {"lmt_price_offset": "1"}),
    ("trigger method bool", {"trigger_method": True}), ("trigger method negative", {"trigger_method": -1}),
    ("fa group a dict", {"fa_group": {}}), ("fa profile number", {"fa_profile": 3}),
])
def test_malformed_restriction_fields_make_the_snapshot_non_authoritative(name, row):
    v = ar.assess(snap([pos()], [order(**row)]), ACCT)
    assert v.authoritative is False and "malformed_order_row" in v.reasons, name


def _real_trade(**order_kw):
    from ib_insync import Contract, Order, OrderStatus, Trade
    o = Order(action="SELL", orderType="STP", totalQuantity=100, auxPrice=9.0, tif="GTC", orderId=3, permId=33, account=ACCT, **order_kw)
    return Trade(contract=Contract(conId=7, symbol="AAA", secType="STK"), order=o, orderStatus=OrderStatus(status="Submitted", remaining=100))


def _assess_real(**order_kw):
    ib = FakeIB(positions=[ib_position("AAA", 100, con_id=7)], trades=[_real_trade(**order_kw)])
    return ar.assess(read(ib), ACCT)


def test_a_real_ib_insync_plain_stop_is_still_protection_with_every_default_field():
    v = _assess_real()
    assert v.authoritative and v.unprotected_positions == [] and v.ignored_protective_orders == 0


@pytest.mark.parametrize("kw", [
    {"activeStartTime": "20271231 09:30:00 US/Eastern"}, {"activeStopTime": "20200101 09:30:00 US/Eastern"},
    {"adjustedOrderType": "LMT", "triggerPrice": 9.5, "adjustedStopPrice": 9.4}, {"adjustedOrderType": "TRAIL"},
    {"triggerMethod": 2}, {"lmtPriceOffset": 0.1}, {"faGroup": "g"}, {"faProfile": "p"},
], ids=lambda c: "+".join(c))
def test_real_ib_insync_stops_with_those_fields_are_read_by_the_adapter_and_never_counted(kw):
    """Codex's offline reproductions, as tests: these used to report authoritative=True, unprotected=0."""
    v = _assess_real(**kw)
    assert v.authoritative and len(v.unprotected_positions) == 1 and v.ignored_protective_orders == 1


def test_adapter_preserves_hold_reason():
    trade = ib_trade()
    trade.orderStatus.whyHeld = "locate"
    result = read(FakeIB(positions=[ib_position()], trades=[trade]))
    assert result["orders"][0]["why_held"] == "locate"
    assert ar.assess(result, ACCT).unprotected_positions


def test_codex_reproduction_two_option_contracts_and_one_inactive_stop_is_never_clean():
    # Two distinct XYZ option contracts, each long 1, ONE Inactive SELL STP for 1 — and no account on the order.
    two = [pos("XYZ", 1, "OPT", con_id=101, strike=100.0), pos("XYZ", 1, "OPT", con_id=102, strike=110.0)]
    stop_no_account = order("XYZ", qty=1, status="Inactive", con_id=101, sec="OPT", account=None)
    v = ar.assess(snap(two, [stop_no_account]), ACCT)
    assert v.authoritative is False and "order_belongs_to_another_or_unknown_account" in v.reasons
    stop = order("XYZ", qty=1, status="Inactive", con_id=101, sec="OPT")
    out = unprotected(two, [stop])
    assert sorted(u["covered_quantity"] for u in out) == [0.0, 0.0] and len(out) == 2     # Inactive protects neither
    active = order("XYZ", qty=1, con_id=101, sec="OPT")
    out = unprotected(two, [active])
    assert len(out) == 1 and out[0]["covered_quantity"] == 0.0                              # one stop covers ONE contract only


def test_different_strikes_and_expiries_are_different_contracts():
    a = pos("XYZ", 1, "OPT", con_id=101, strike=100.0)
    b = pos("XYZ", 1, "OPT", con_id=102, strike=100.0, expiry="20270219")
    s = order("XYZ", qty=1, con_id=101, sec="OPT")
    assert [u["symbol"] for u in unprotected([a, b], [s])] == ["XYZ"]
    assert unprotected([a], [s]) == []


def test_a_stop_on_the_same_ticker_but_another_contract_does_not_protect():
    assert unprotected([pos(con_id=1)], [order(con_id=2)])
    assert unprotected([pos("AAA", sec="STK", con_id=1)], [order("AAA", sec="OPT", con_id=2)])


def test_opposite_side_limit_and_partial_stops():
    assert unprotected([pos(qty=100)], [order(action="BUY", otype="STP")])
    assert unprotected([pos(qty=-100)], [order(action="SELL", otype="STP")])
    assert unprotected([pos(qty=100)], [order(action="SELL", otype="LMT")])
    assert unprotected([pos(qty=100)], [order(qty=60)])[0]["covered_quantity"] == 60.0
    two = [order(qty=60, order_id=1, perm_id=1), order(qty=40, order_id=2, perm_id=2)]
    assert unprotected([pos(qty=100)], two) == []


@pytest.mark.parametrize("name,kw", [
    ("inactive", {"status": "Inactive"}), ("pending cancel", {"status": "PendingCancel"}), ("pending submit", {"status": "PendingSubmit"}),
    ("api pending", {"status": "ApiPending"}), ("cancelled", {"status": "Cancelled"}),
    ("conditional", {"conditions_count": 1}), ("no trigger price", {"stop_price": None}), ("zero trigger", {"stop_price": 0.0}),
], ids=lambda x: x if isinstance(x, str) else "")
def test_unconfirmed_or_unexecutable_stops_never_count_and_are_reported(name, kw):
    out = unprotected([pos()], [order(**kw)])
    assert out and out[0]["covered_quantity"] == 0.0
    done = kw.get("status") in ("Cancelled",)
    v = ar.assess(snap([pos()], [order(**kw)]), ACCT)
    assert (v.ignored_protective_orders == 0) if done else (v.ignored_protective_orders == 1)


def test_a_child_waiting_on_a_resting_parent_is_not_protection_but_a_filled_parents_child_is():
    parent = order(otype="LMT", action="BUY", order_id=5, perm_id=55, status="Submitted")
    child = order(order_id=6, perm_id=66, parent_id=5)
    assert unprotected([pos()], [parent, child])                                      # parent still resting: not a live stop
    assert unprotected([pos()], [child]) == []                                        # parent gone (filled): the stop is live


def test_oca_members_are_mutually_exclusive_and_count_once():
    a = order(qty=100, order_id=1, perm_id=1, oca_group="g1")
    b = order(qty=100, order_id=2, perm_id=2, oca_group="g1", stop_price=8.0)
    assert unprotected([pos(qty=200)], [a, b])[0]["covered_quantity"] == 100.0        # not 200
    c = order(qty=100, order_id=3, perm_id=3, oca_group="g2")
    assert unprotected([pos(qty=200)], [a, b, c]) == []                                # two groups are two independent stops
    assert unprotected([pos(qty=200)], [a, order(qty=100, order_id=4, perm_id=4)]) == []   # grouped + ungrouped add


def test_codex_reproduction_duplicate_position_rows_cannot_share_one_stop():
    v = ar.assess(snap([pos("X", 1, con_id=123), pos("X", 1, con_id=123)], [order("X", qty=1, con_id=123)]), "DU1234567")
    assert v.authoritative is False and v.reasons == ["duplicate_position_identity"] and v.unprotected_positions == []


@pytest.mark.parametrize("name,kw", [
    ("future good-after time", {"good_after_time": "20271231 09:30:00 US/Eastern"}), ("good-till date", {"good_till_date": "20261231 16:00:00"}),
    ("hidden", {"hidden": True}), ("algo", {"algo_strategy": "Adaptive"}), ("IOC", {"tif": "IOC"}), ("GTD", {"tif": "GTD"}),
    ("opening only", {"tif": "OPG"}), ("no tif", {"tif": None}),
], ids=lambda x: x if isinstance(x, str) else "")
def test_a_stop_with_any_execution_restriction_is_uncertain_and_never_clears_coverage(name, kw):
    out = unprotected([pos()], [order(**kw)])
    assert out and out[0]["covered_quantity"] == 0.0 and out[0]["uncounted_stop_orders"] == 1


def test_a_plain_gtc_or_day_stop_still_counts_and_outside_rth_alone_is_not_a_restriction():
    assert unprotected([pos()], [order(tif="GTC")]) == [] and unprotected([pos()], [order(tif="DAY")]) == []
    assert unprotected([pos()], [order(outside_rth=True)]) == []


def test_one_oca_group_spanning_two_contracts_credits_neither():
    a, b = pos("A", 100, con_id=1), pos("B", 100, con_id=2)
    sa = order("A", qty=100, con_id=1, order_id=1, perm_id=1, oca_group="shared")
    sb = order("B", qty=100, con_id=2, order_id=2, perm_id=2, oca_group="shared")
    out = unprotected([a, b], [sa, sb])
    assert sorted(u["symbol"] for u in out) == ["A", "B"] and all(u["covered_quantity"] == 0.0 for u in out)
    # the same group on ONE contract (two exits) is still exclusive-and-counted-once, as before
    one = [order(qty=100, order_id=3, perm_id=3, oca_group="g"), order(qty=100, order_id=4, perm_id=4, oca_group="g")]
    assert unprotected([pos(qty=100)], one) == []


def test_the_same_contract_on_another_account_is_a_blocking_condition_not_a_match():
    v = ar.assess(snap([pos(account=OTHER)], [order()]), ACCT)
    assert v.authoritative is False and "position_belongs_to_another_or_unknown_account" in v.reasons


# ── every doubt is non-authoritative and never flat ─────────────────────────

BAD = {
    "not connected": (lambda s: s.update(connected=False), "broker_session_not_connected"),
    "not connected after": (lambda s: s.update(connected_after=False), "broker_session_not_connected"),
    "connected truthy": (lambda s: s.update(connected=1), "broker_session_not_connected"),
    "two accounts": (lambda s: s.update(managed_accounts=[ACCT, OTHER]), "managed_accounts_do_not_equal_the_expected_single_account"),
    "account changed during capture": (lambda s: s.update(managed_accounts_after=[OTHER]), "managed_accounts_do_not_equal_the_expected_single_account"),
    "no accounts": (lambda s: s.update(managed_accounts=[]), "managed_accounts_do_not_equal_the_expected_single_account"),
    "accounts a string": (lambda s: s.update(managed_accounts=ACCT), "managed_accounts_do_not_equal_the_expected_single_account"),
    "session changed": (lambda s: s.update(session_changed=True), "session_changed_or_unverified_during_capture"),
    "session unverified": (lambda s: s.update(session_changed=None), "session_changed_or_unverified_during_capture"),
    "positions failed": (lambda s: s.update(positions_source="failed:TimeoutError"), "positions_not_positively_read"),
    "positions not requested": (lambda s: s.update(positions_source="not_requested"), "positions_not_positively_read"),
    "positions overlapping": (lambda s: s.update(positions_source="failed:overlapping_request_in_flight"), "positions_not_positively_read"),
    "orders cache": (lambda s: s.update(orders_source="cache"), "orders_not_positively_read"),
    "orders no response": (lambda s: s.update(orders_source="failed:TypeError"), "orders_not_positively_read"),
    "positions missing": (lambda s: s.pop("positions"), "positions_missing_or_not_a_list"),
    "positions not a list": (lambda s: s.update(positions="x"), "positions_missing_or_not_a_list"),
    "orders missing": (lambda s: s.pop("orders"), "orders_missing_or_not_a_list"),
    "orders not a list": (lambda s: s.update(orders={}), "orders_missing_or_not_a_list"),
    "position not a dict": (lambda s: s.update(positions=[1]), "malformed_position_row"),
    "position qty bool": (lambda s: s.update(positions=[pos(qty=True)]), "malformed_position_row"),
    "position qty string": (lambda s: s.update(positions=[pos(qty="5")]), "malformed_position_row"),
    "position qty nan": (lambda s: s.update(positions=[pos(qty=float("nan"))]), "malformed_position_row"),
    "position qty inf": (lambda s: s.update(positions=[pos(qty=float("inf"))]), "malformed_position_row"),
    "position qty absurd": (lambda s: s.update(positions=[pos(qty=1e30)]), "malformed_position_row"),
    "position avg_cost string": (lambda s: s.update(positions=[pos(avg_cost="x")]), "malformed_position_row"),
    "position avg_cost nan": (lambda s: s.update(positions=[pos(avg_cost=float("nan"))]), "malformed_position_row"),
    "position avg_cost negative": (lambda s: s.update(positions=[pos(avg_cost=-1.0)]), "malformed_position_row"),
    "position avg_cost absurd": (lambda s: s.update(positions=[pos(avg_cost=1e12)]), "malformed_position_row"),
    "position no con id": (lambda s: s.update(positions=[pos(con_id=None)]), "malformed_contract"),
    "position con id zero": (lambda s: s.update(positions=[pos(con_id=0)]), "malformed_contract"),
    "position con id bool": (lambda s: s.update(positions=[pos(con_id=True)]), "malformed_contract"),
    "position con id string": (lambda s: s.update(positions=[pos(con_id="1")]), "malformed_contract"),
    "position unhashable con id": (lambda s: s.update(positions=[pos(con_id=[1])]), "malformed_contract"),
    "position no symbol": (lambda s: s.update(positions=[pos(symbol="")]), "malformed_contract"),
    "position padded symbol": (lambda s: s.update(positions=[pos(symbol=" AAA")]), "malformed_contract"),
    "position unprintable symbol": (lambda s: s.update(positions=[pos(symbol="A\x00B")]), "malformed_contract"),
    "position long symbol": (lambda s: s.update(positions=[pos(symbol="X" * 65)]), "malformed_contract"),
    "position no sec type": (lambda s: s.update(positions=[pos(sec=None)]), "malformed_contract"),
    "position unsupported type": (lambda s: s.update(positions=[pos(sec="ZZZ")]), "unsupported_security_type"),
    "position combo": (lambda s: s.update(positions=[pos(sec="BAG")]), "unsupported_combination_contract"),
    "option without expiry": (lambda s: s.update(positions=[pos(sec="OPT", expiry=None)]), "malformed_option_contract"),
    "option bad right": (lambda s: s.update(positions=[pos(sec="OPT", right="X")]), "malformed_option_contract"),
    "option no strike": (lambda s: s.update(positions=[pos(sec="OPT", strike=None)]), "malformed_option_contract"),
    "position no account": (lambda s: s.update(positions=[pos(account=None)]), "malformed_position_row"),
    "position other account": (lambda s: s.update(positions=[pos(account=OTHER)]), "position_belongs_to_another_or_unknown_account"),
    "order not a dict": (lambda s: s.update(orders=["x"]), "malformed_order_row"),
    "order no account": (lambda s: s.update(orders=[order(account=None)]), "order_belongs_to_another_or_unknown_account"),
    "order blank account": (lambda s: s.update(orders=[order(account="")]), "order_belongs_to_another_or_unknown_account"),
    "order other account": (lambda s: s.update(orders=[order(account=OTHER)]), "order_belongs_to_another_or_unknown_account"),
    "order combo": (lambda s: s.update(orders=[order(sec="BAG")]), "unsupported_combination_contract"),
    "order no con id": (lambda s: s.update(orders=[order(con_id=None)]), "malformed_contract"),
    "order bad action": (lambda s: s.update(orders=[order(action="HOLD")]), "malformed_order_row"),
    "order no type": (lambda s: s.update(orders=[order(otype="")]), "malformed_order_row"),
    "order qty nan": (lambda s: s.update(orders=[order(qty=float("nan"))]), "malformed_order_row"),
    "order qty negative": (lambda s: s.update(orders=[order(qty=-1.0, remaining=-1.0)]), "malformed_order_row"),
    "order remaining negative": (lambda s: s.update(orders=[order(remaining=-1.0)]), "malformed_order_row"),
    "order remaining exceeds quantity": (lambda s: s.update(orders=[order(qty=10.0, remaining=11.0)]), "malformed_order_row"),
    "order remaining none": (lambda s: s.update(orders=[order(remaining=None, **{})] and [dict(order(), remaining=None)]), "malformed_order_row"),
    "order stop price nan": (lambda s: s.update(orders=[order(stop_price=float("nan"))]), "malformed_order_row"),
    "order stop price negative": (lambda s: s.update(orders=[order(stop_price=-1.0)]), "malformed_order_row"),
    "order limit price string": (lambda s: s.update(orders=[order(limit_price="1")]), "malformed_order_row"),
    "order no identity": (lambda s: s.update(orders=[order(order_id=None, perm_id=None)]), "malformed_order_row"),
    "order id bool": (lambda s: s.update(orders=[order(order_id=True, perm_id=None)]), "malformed_order_row"),
    "order id unhashable": (lambda s: s.update(orders=[order(order_id=[1])]), "malformed_order_row"),
    "order parent bad": (lambda s: s.update(orders=[order(parent_id="x")]), "malformed_order_row"),
    "order transmit missing": (lambda s: s.update(orders=[dict(order(), transmit=None)]), "malformed_order_row"),
    "order conditions negative": (lambda s: s.update(orders=[order(conditions_count=-1)]), "malformed_order_row"),
    "order oca group a list": (lambda s: s.update(orders=[order(oca_group=["g"])]), "malformed_order_row"),
    "order status list": (lambda s: s.update(orders=[order(status=["Submitted"])]), "malformed_order_row"),
    "order status missing": (lambda s: s.update(orders=[dict(order(), status=None)]), "malformed_order_row"),
    "order unknown status": (lambda s: s.update(orders=[order(status="Teleporting")]), "unknown_order_status"),
    "duplicate position identity": (lambda s: s.update(positions=[pos(), pos()]), "duplicate_position_identity"),
    "duplicate zero position": (lambda s: s.update(positions=[pos(), pos(qty=0.0)]), "duplicate_position_identity"),
    "order hidden missing": (lambda s: s.update(orders=[dict(order(), hidden=None)]), "malformed_order_row"),
    "order outside rth missing": (lambda s: s.update(orders=[dict(order(), outside_rth=None)]), "malformed_order_row"),
    "order good after a list": (lambda s: s.update(orders=[order(good_after_time=["x"])]), "malformed_order_row"),
    "order trail price nan": (lambda s: s.update(orders=[order(trail_stop_price=float("nan"))]), "malformed_order_row"),
    "duplicate order id": (lambda s: s.update(orders=[order(), order(perm_id=12)]), "duplicate_order_identity"),
    "duplicate perm id": (lambda s: s.update(orders=[order(), order(order_id=2)]), "duplicate_order_identity"),
}


@pytest.mark.parametrize("name", list(BAD))
def test_every_doubt_is_non_authoritative_and_flat_stays_unknown(name):
    mutate, reason = BAD[name]
    s = snap([pos()], [order()])
    mutate(s)
    v = ar.assess(s, ACCT)
    assert v.authoritative is False and v.flat is None, name
    assert reason in v.reasons, (name, v.reasons)
    assert v.fingerprint is None and v.positions == 0 and v.unprotected_positions == []


@pytest.mark.parametrize("account", ["", "DU", "DUabc", "U1234567", "du1234567", None, 5, "DU1234567 ", "DU١٢٣"])
def test_only_a_well_formed_paper_account_can_be_expected(account):
    v = ar.assess(snap(), account)
    assert v.authoritative is False and v.reasons == ["expected_account_not_a_paper_account"]


@pytest.mark.parametrize("junk", [None, [], "x", 5, 1.5, ()])
def test_a_snapshot_that_is_not_a_mapping_never_raises(junk):
    v = ar.assess(junk, ACCT)
    assert v.authoritative is False and v.flat is None and v.reasons == ["snapshot_not_a_mapping"]


def test_an_empty_dict_is_non_authoritative_with_the_blocking_reasons():
    v = ar.assess({}, ACCT)
    assert v.authoritative is False and "broker_session_not_connected" in v.reasons and "positions_not_positively_read" in v.reasons


def test_the_assessor_never_raises_even_when_validation_is_somehow_bypassed(monkeypatch):
    monkeypatch.setattr(ar, "validate_snapshot", lambda s, a: [])
    v = ar.assess(snap([pos(avg_cost="x")], []), ACCT)                     # would raise ValueError inside fingerprint
    assert v.authoritative is False and v.flat is None and v.reasons == ["internal_error:InvalidOperation"] or v.reasons[0].startswith("internal_error:")


def test_a_hostile_snapshot_with_a_huge_symbol_or_nested_junk_does_not_raise():
    s = snap([pos(symbol="Z" * 100_000)], [dict(order(), symbol={"a": 1})])
    assert ar.assess(s, ACCT).authoritative is False


def test_the_verdict_dict_is_labelled_with_its_scope_and_masks_the_account():
    d = ar.assess(snap(), ACCT).as_dict()
    assert "supported_security_types" in d["scope"] and d["account_suffix"] == "4567" and ACCT not in str(d)


# ── fingerprint ─────────────────────────────────────────────────────────────

def fp(s, account=ACCT):
    v = ar.assess(s, account)
    assert v.authoritative, v.reasons
    return v.fingerprint


def test_the_fingerprint_is_stable_and_ignores_done_orders_and_zero_rows():
    base = fp(snap([pos()], [order()]))
    assert fp(snap([pos()], [order()])) == base
    extra = snap([pos(), pos("ZERO", qty=0.0, con_id=5)], [order(), order(status="Cancelled", order_id=9, perm_id=9)])
    assert fp(extra) == base


@pytest.mark.parametrize("name,changed", [
    ("quantity", snap([pos(qty=101)], [order()])), ("symbol", snap([pos("BBB")], [order()])), ("con id", snap([pos(con_id=2)], [order()])),
    ("avg cost exact", snap([pos(avg_cost=10.0000001)], [order()])), ("no order", snap([pos()], [])),
    ("remaining", snap([pos()], [order(remaining=50)])), ("status", snap([pos()], [order(status="PreSubmitted")])),
    ("order id", snap([pos()], [order(order_id=2)])), ("perm id", snap([pos()], [order(perm_id=12)])),
    ("parent link", snap([pos()], [order(parent_id=3)])), ("oca group", snap([pos()], [order(oca_group="g")])),
    ("oca type", snap([pos()], [order(oca_type=1)])), ("tif", snap([pos()], [order(tif="DAY")])),
    ("transmit", snap([pos()], [order(transmit=False)])), ("conditions", snap([pos()], [order(conditions_count=2)])),
    ("stop price", snap([pos()], [order(stop_price=8.5)])), ("limit price", snap([pos()], [order(limit_price=8.4)])),
    ("good after", snap([pos()], [order(good_after_time="20271231 09:30:00")])), ("good till", snap([pos()], [order(good_till_date="20261231")])),
    ("outside rth", snap([pos()], [order(outside_rth=True)])), ("hidden", snap([pos()], [order(hidden=True)])),
    ("algo", snap([pos()], [order(algo_strategy="Adaptive")])), ("trail stop", snap([pos()], [order(trail_stop_price=7.5)])),
    ("trailing percent", snap([pos()], [order(trailing_percent=2.0)])),
    ("order side", snap([pos()], [order(action="BUY")])), ("order contract", snap([pos(), pos("B", con_id=3)], [order(con_id=3, symbol="B")])),
    ("extra position", snap([pos(), pos("CCC", sec="OPT", con_id=7)], [order()])),
    ("option strike", snap([pos("X", sec="OPT", con_id=7, strike=105.0)], [])), ("option expiry", snap([pos("X", sec="OPT", con_id=7, expiry="20270219")], [])),
], ids=lambda x: x if isinstance(x, str) else "")
def test_every_safety_relevant_field_changes_the_fingerprint(name, changed):
    base = snap([pos()], [order()])
    if name.startswith("option"):
        base = snap([pos("X", sec="OPT", con_id=7)], [])
    assert fp(changed) != fp(base), name


def test_two_offsetting_contracts_of_one_symbol_fingerprint_differently_from_one():
    one = snap([pos("XYZ", 1, "OPT", con_id=101)], [])
    two = snap([pos("XYZ", 1, "OPT", con_id=101), pos("XYZ", -1, "OPT", con_id=102)], [])
    assert fp(one) != fp(two)


def test_the_fingerprint_is_bound_to_the_account():
    a = fp(snap())
    other = ar.assess(snap(managed_accounts=[OTHER], managed_accounts_after=[OTHER]), OTHER)
    assert other.authoritative and other.fingerprint != a


def test_snapshots_match_only_when_both_are_authoritative_and_equal():
    a, b = ar.assess(snap([pos()]), ACCT), ar.assess(snap([pos()]), ACCT)
    assert ar.snapshots_match(a, b) is True
    assert ar.snapshots_match(a, ar.assess(snap([pos(qty=1)]), ACCT)) is False
    bad = ar.assess(snap(connected=False), ACCT)
    assert ar.snapshots_match(bad, bad) is False and ar.snapshots_match(a, bad) is False


# ── ledger comparison needs exact account and contract identity ─────────────

def test_ledger_comparison_is_by_account_and_contract_and_refuses_anything_looser():
    s = snap([pos("AAA", 100, con_id=1), pos("BBB", 5, con_id=2), pos("EQ", 7, con_id=3)])
    v = ar.assess(s, ACCT)

    def row(con_id, q, account=ACCT):
        return {"account": account, "con_id": con_id, "quantity": q}
    out = ar.compare_with_ledger(v, s, [row(1, 100), row(4, 3), row(3, 6)], ACCT)
    assert out == {"compared": True, "in_broker_not_in_ledger": [2], "in_ledger_not_at_broker": [4], "quantity_mismatch": [3]}
    assert ar.compare_with_ledger(ar.assess(snap(connected=False), ACCT), s, [], ACCT)["reason"] == "snapshot_not_authoritative"
    for bad in ({"symbol": "AAA", "quantity": 100}, row(1, 100, account=OTHER), row(0, 1), row(True, 1), row(1, "x"), "row", row(None, 1)):
        assert ar.compare_with_ledger(v, s, [bad], ACCT)["reason"] == "ledger_identity_insufficient", bad
    assert ar.compare_with_ledger(v, s, [row(1, 1)], ACCT)["compared"] is True
    broken = dict(s, positions=[{"account": ACCT}])
    assert ar.compare_with_ledger(v, broken, [row(1, 1)], ACCT)["reason"] == "ledger_identity_insufficient"


# ── take_and_assess ─────────────────────────────────────────────────────────

def test_a_broker_without_the_read_is_non_authoritative():
    v, snap_ = asyncio.run(ar.take_and_assess(object(), ACCT))
    assert v.authoritative is False and v.flat is None and v.reasons == ["broker_has_no_authoritative_snapshot_read"] and snap_ is None


def test_a_raising_read_is_non_authoritative_and_reports_only_the_exception_type():
    class Broker:
        async def read_account_snapshot(self):
            raise RuntimeError("sk-secret-do-not-print")
    v, snap_ = asyncio.run(ar.take_and_assess(Broker(), ACCT))
    assert v.reasons == ["snapshot_read_failed:RuntimeError"] and "secret" not in str(v.as_dict()) and snap_ is None


def test_a_good_read_is_judged_and_a_non_mapping_read_is_not_authoritative():
    class Good:
        async def read_account_snapshot(self):
            return snap()
    v, s = asyncio.run(ar.take_and_assess(Good(), ACCT))
    assert v.authoritative and s is not None

    class Junk:
        async def read_account_snapshot(self):
            return "nope"
    v, s = asyncio.run(ar.take_and_assess(Junk(), ACCT))
    assert v.authoritative is False and s is None


# ── IBKRClient.read_account_snapshot: positively requested responses, never a cache ──

class _O:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def ib_contract(symbol="AAA", sec="STK", con_id=7, **kw):
    return _O(symbol=symbol, secType=sec, conId=con_id, lastTradeDateOrContractMonth=kw.get("expiry", ""), strike=kw.get("strike", 0.0),
              right=kw.get("right", ""))


def ib_position(symbol="AAA", qty=10, sec="STK", account=ACCT, con_id=7, **kw):
    return _O(account=account, contract=ib_contract(symbol, sec, con_id, **kw), position=qty, avgCost=5.0)


def ib_trade(symbol="AAA", status="Submitted", otype="STP", action="SELL", con_id=7, **kw):
    return _O(order=_O(clientId=1, orderId=3, permId=33, parentId=0, account=ACCT, action=action, orderType=otype, totalQuantity=10.0,
                       lmtPrice=1.7976931348623157e308, auxPrice=9.5, tif="GTC", ocaGroup="", ocaType=0, transmit=True, conditions=[]),
              contract=ib_contract(symbol, "STK", con_id), orderStatus=_O(status=status, remaining=10.0, whyHeld=""))


_UNSET = object()


class FakeIB:
    """Records every call. `reqPositionsAsync` / `reqAllOpenOrdersAsync` answer with the scripted replies; `openTrades()` is a
    STALE shared cache that a correct read must never use."""
    def __init__(self, positions=_UNSET, trades=_UNSET, stale_cache=(), accounts=(ACCT,), connected=True, futures=None, **fail):
        self._p, self._t, self.stale, self.fail = ([] if positions is _UNSET else positions), ([] if trades is _UNSET else trades), list(stale_cache), fail
        self._accounts, self._connected, self.calls = accounts, connected, []
        self.wrapper = _O(openOrder=lambda *a: None, orderStatus=lambda *a: None, openOrderEnd=lambda: None, _futures=futures if futures is not None else {})
        self.client = _O(_startTime=1000.0)
        self.after = {}                                  # mutate between the reads

    def isConnected(self):
        return self._connected

    def managedAccounts(self):
        if self._accounts is None:
            raise RuntimeError("no accounts")
        return self._accounts

    async def reqPositionsAsync(self):
        self.calls.append("reqPositionsAsync")
        if "pos_error" in self.fail:
            raise self.fail["pos_error"]
        return self._p

    async def reqAllOpenOrdersAsync(self):
        self.calls.append("reqAllOpenOrdersAsync")
        for k, v in self.after.items():
            setattr(self if k != "start" else self.client, "_connected" if k == "connected" else ("_accounts" if k == "accounts" else "_startTime"), v)
        if "ord_error" in self.fail:
            raise self.fail["ord_error"]
        if isinstance(self._t, list):
            for t in self._t:
                o, st = t.order, t.orderStatus
                self.wrapper.openOrder(o.orderId, t.contract, o, st)
                self.wrapper.orderStatus(o.orderId, st.status, 0, st.remaining, 0, o.permId, o.parentId, 0, o.clientId, st.whyHeld, 0)
            self.wrapper.openOrderEnd()
        return self._t

    def openTrades(self):
        raise AssertionError("read_account_snapshot used the shared openTrades() cache")


def client(ib):
    from app.broker.ibkr_client import IBKRClient
    c = IBKRClient.__new__(IBKRClient)
    c.ib, c._connected = ib, True
    return c


def read(ib):
    return asyncio.run(client(ib).read_account_snapshot())


def test_the_snapshot_is_built_only_from_the_responses_to_its_own_requests():
    ib = FakeIB(positions=[ib_position(), ib_position("OPTX", 2, sec="OPT", con_id=9, expiry="20270115", strike=100.0, right="C")],
                trades=[ib_trade()])
    s = read(ib)
    assert s["positions_source"] == s["orders_source"] == "refreshed" and len(s["positions"]) == 2 and len(s["orders"]) == 1
    assert ib.calls == ["reqPositionsAsync", "reqAllOpenOrdersAsync"]
    assert s["orders"][0]["limit_price"] is None and s["orders"][0]["stop_price"] == 9.5           # UNSET_DOUBLE is "no price"
    v = ar.assess(s, ACCT)
    assert v.authoritative and v.positions == 2 and [u["symbol"] for u in v.unprotected_positions] == ["OPTX"]


def test_a_stale_populated_cache_never_substitutes_for_an_empty_fresh_reply():
    ib = FakeIB(positions=[], trades=[], stale_cache=[ib_trade()])        # openTrades() would raise if touched
    s = read(ib)
    assert s["orders"] == [] and ar.assess(s, ACCT).flat is True


@pytest.mark.parametrize("which", ["positions", "orders"])
@pytest.mark.parametrize("reply", [None, "x", {}, 5, ()], ids=["none", "string", "dict", "int", "tuple"])
def test_a_missing_or_malformed_reply_is_not_an_empty_list(which, reply):
    ib = FakeIB(positions=reply if which == "positions" else [], trades=reply if which == "orders" else [])
    s = read(ib)
    assert s[f"{which}_source"] == "failed:TypeError" and ar.assess(s, ACCT).flat is None


def test_a_failed_or_timed_out_request_is_recorded_and_never_raises():
    s = read(FakeIB(pos_error=TimeoutError()))
    assert s["positions_source"] == "failed:TimeoutError" and ar.assess(s, ACCT).flat is None
    s = read(FakeIB(ord_error=ConnectionError()))
    assert s["orders_source"] == "failed:ConnectionError" and ar.assess(s, ACCT).flat is None


def test_a_disconnected_or_unreadable_session_makes_no_request():
    ib = FakeIB(connected=False)
    s = read(ib)
    assert s["connected"] is False and ib.calls == [] and ar.assess(s, ACCT).flat is None
    s = read(FakeIB(accounts=None))
    assert s["error"] == "RuntimeError" and ar.assess(s, ACCT).flat is None


@pytest.mark.parametrize("key", ["positions", "openOrders"])
def test_an_overlapping_request_of_the_same_kind_makes_the_capture_refuse_to_start(key):
    ib = FakeIB(futures={key: _O(done=lambda: False)})
    s = read(ib)
    assert ib.calls == [] or "reqPositionsAsync" not in ib.calls or key != "positions"
    assert (s["positions_source"] if key == "positions" else s["orders_source"]) == "failed:ConnectionError"
    assert ar.assess(s, ACCT).authoritative is False


def test_a_finished_stale_future_is_not_an_in_flight_request():
    ib = FakeIB(futures={"positions": _O(done=lambda: True)})
    assert read(ib)["positions_source"] == "refreshed"


@pytest.mark.parametrize("change,reason", [
    ({"connected": False}, "broker_session_not_connected"),
    ({"accounts": [OTHER]}, "managed_accounts_do_not_equal_the_expected_single_account"),
    ({"start": 2000.0}, "session_changed_or_unverified_during_capture"),
], ids=["disconnect", "account change", "reconnect"])
def test_a_change_of_connection_account_or_session_during_the_capture_is_detected(change, reason):
    ib = FakeIB(positions=[], trades=[])
    ib.after = change
    s = read(ib)
    v = ar.assess(s, ACCT)
    assert v.authoritative is False and reason in v.reasons and v.flat is None


def test_concurrent_reads_of_one_kind_are_serialised_across_every_call_site(monkeypatch):
    """The snapshot, confirm_symbol_flat and get_open_orders all use the one coordinator: they never overlap on the wire."""
    import app.broker.ibkr_client as mod
    monkeypatch.setattr(mod, "SNAPSHOT_LOCK_WAIT_SECONDS", 2.0)
    active, peak, calls = [0], [0], []

    class Slow(FakeIB):
        async def reqAllOpenOrdersAsync(self):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            calls.append("orders")
            await asyncio.sleep(0.05)
            active[0] -= 1
            self.wrapper.openOrderEnd()
            return []

        async def reqPositionsAsync(self):
            await asyncio.sleep(0.01)
            return []

    async def go():
        c = client(Slow())
        c.ib.openTrades = lambda: []
        return await asyncio.gather(c.read_account_snapshot(), c.get_open_orders(refresh=True), c.confirm_symbol_flat("AAA"),
                                    c.read_account_snapshot())
    results = asyncio.run(go())
    assert peak[0] == 1 and len(calls) == 4                                    # four readers, never two at once
    assert [r["orders_source"] for r in (results[0], results[3])] == ["refreshed", "refreshed"]


def test_a_reader_that_cannot_get_the_lock_reports_busy_and_the_first_is_undisturbed(monkeypatch):
    import app.broker.ibkr_client as mod
    monkeypatch.setattr(mod, "SNAPSHOT_LOCK_WAIT_SECONDS", 0.02)

    class Slow(FakeIB):
        async def reqPositionsAsync(self):
            await asyncio.sleep(0.15)
            return []

    async def go():
        c = client(Slow())
        first = asyncio.create_task(c.read_account_snapshot())
        await asyncio.sleep(0.01)
        second = await c.read_account_snapshot()
        return await first, second
    first, second = asyncio.run(go())
    assert second["positions_source"] == "failed:ConnectionError" and ar.assess(second, ACCT).flat is None
    assert first["positions_source"] == "refreshed"


def test_a_timeout_quarantines_the_kind_so_a_late_reply_cannot_be_taken_for_a_fresh_one(monkeypatch):
    import app.broker.ibkr_client as mod
    monkeypatch.setattr(mod, "OPEN_ORDERS_TIMEOUT_SECONDS", 0.02)

    class Stuck(FakeIB):
        stuck = True

        def openTrades(self):                                       # only the legacy reader touches the cache
            return []

        async def reqPositionsAsync(self):
            if Stuck.stuck:
                await asyncio.sleep(1)
            return []

    async def go():
        c = client(Stuck())
        first = await c.read_account_snapshot()                     # times out
        Stuck.stuck = False
        second = await c.read_account_snapshot()                    # would succeed — but a late reply might still arrive
        legacy = await c.confirm_symbol_flat("AAA")                  # legacy readers are not quarantined (their old semantics)
        return first, second, legacy
    first, second, legacy = asyncio.run(go())
    assert first["positions_source"] == "failed:TimeoutError"
    assert second["positions_source"] == "failed:ConnectionError" and ar.assess(second, ACCT).flat is None
    assert legacy is not None


def test_quarantine_requires_new_session(monkeypatch):
    import app.broker.ibkr_client as mod
    monkeypatch.setattr(mod, "OPEN_ORDERS_TIMEOUT_SECONDS", 0.02)

    class Once(FakeIB):
        first = True

        async def reqPositionsAsync(self):
            if Once.first:
                Once.first = False
                await asyncio.sleep(1)
            return []

    async def go():
        c = client(Once())
        await c.read_account_snapshot()
        assert (await c.read_account_snapshot())["positions_source"] == "failed:ConnectionError"
        c.ib.client._startTime += 1
        return await c.read_account_snapshot()
    assert asyncio.run(go())["positions_source"] == "refreshed"


def test_a_snapshot_with_no_rows_reads_as_a_flat_account():
    assert ar.assess(read(FakeIB()), ACCT).flat is True


def test_the_coordinator_lock_is_released_after_a_failed_read():
    c = client(FakeIB(pos_error=RuntimeError()))
    asyncio.run(c.read_account_snapshot())
    assert not any(lock.locked() for lock in c._read_locks.values())


# ── read-only proof ─────────────────────────────────────────────────────────

WRITE_NAMES = {"placeOrder", "cancelOrder", "reqGlobalCancel", "modifyOrder", "exerciseOptions", "replaceFA", "reqAutoOpenOrders",
               "place_order", "place_equity_order", "cancel_all_open_orders", "cancel_open_orders", "cancel_orders_by_id", "sendMsg",
               "openTrades"}


def test_neither_the_module_nor_the_broker_read_names_any_write_call_or_the_shared_cache():
    tree = ast.parse((APP / "services" / "authoritative_reconciliation.py").read_text())
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & WRITE_NAMES
    broker = ast.parse((APP / "broker" / "ibkr_client.py").read_text())
    method = next(n for n in ast.walk(broker) if isinstance(n, ast.AsyncFunctionDef) and n.name == "read_account_snapshot")
    used = {n.attr for n in ast.walk(method) if isinstance(n, ast.Attribute)}
    assert not used & WRITE_NAMES and {"reqPositionsAsync", "reqAllOpenOrdersAsync"} <= used


def test_the_two_requests_it_makes_are_on_the_wire_allowlist_and_pass_with_writes_off(monkeypatch):
    """Runtime: the real ib_insync Client, a recording wire, writes OFF — reqPositions (61) and reqAllOpenOrders (16) reach it."""
    from ib_insync import IB
    from ib_insync.client import Client
    monkeypatch.setenv(wg.ENV_FLAG, "false")
    wg.reset_refused_count_for_tests()
    ib = IB()
    sent = []
    ib.client.conn = MagicMock(sendMsg=lambda d: sent.append(bytes(d)), numBytesSent=0, numMsgSent=0)
    ib.client.connState = Client.CONNECTED
    ib.client._apiReady, ib.client._startTime = True, 0
    ib.client.reqPositions()
    ib.client.reqAllOpenOrders()
    assert [int(m[4:].split(b"\0", 1)[0]) for m in sent] == [61, 16] and wg.refused_count() == 0


def test_the_whole_read_runs_through_a_guarded_ib_with_writes_off_and_sends_nothing_refused(monkeypatch):
    monkeypatch.setenv(wg.ENV_FLAG, "false")
    wg.reset_refused_count_for_tests()
    ib = wg.make_guarded_ib()
    ib.isConnected = lambda: True
    ib.managedAccounts = lambda: [ACCT]
    ib.reqPositionsAsync = AsyncMock(return_value=[ib_position()])
    async def empty_read():
        ib.wrapper.openOrderEnd()
        return []
    ib.reqAllOpenOrdersAsync = empty_read
    s = read(ib)
    assert ar.assess(s, ACCT).authoritative and wg.refused_count() == 0


# ── the route: operator-only, body not URL, fail closed ─────────────────────

def _app():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import rate_limit as rl
    from app.api.routes import risk
    app = FastAPI()
    app.include_router(risk.router, prefix="/api/risk")
    app.dependency_overrides[rl.rate_limit] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


class RouteBroker:
    def __init__(self, s):
        self.s = s

    async def read_account_snapshot(self):
        return copy.deepcopy(self.s)

    def __getattr__(self, name):
        if name.startswith(("place", "cancel")):
            raise AssertionError(f"route touched {name}")
        raise AttributeError(name)


URL = "/api/risk/reconciliation/authoritative"


@pytest.fixture
def operator_key(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "secret_key", "operator-key")
    return {"X-Api-Key": "operator-key"}


@pytest.mark.parametrize("writes", ["false", "true"])
def test_the_route_is_read_only_and_works_with_writes_off(monkeypatch, operator_key, writes):
    monkeypatch.setenv(wg.ENV_FLAG, writes)
    broker = RouteBroker(snap([pos()], [order("ORPH", con_id=9)]))
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        res = _app().post(URL, json={"expected_account": ACCT}, headers=operator_key)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["authoritative"] is True and body["flat"] is False and body["account_suffix"] == "4567"
    assert body["positions_detail"] == [{"symbol": "AAA", "sec_type": "STK", "quantity": 100.0}]
    assert body["orders_detail"][0]["symbol"] == "ORPH" and ACCT not in res.text


def test_the_route_reports_unknown_not_flat_when_the_snapshot_is_not_authoritative(monkeypatch, operator_key):
    broker = RouteBroker(snap(orders_source="cache"))
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        body = _app().post(URL, json={"expected_account": ACCT}, headers=operator_key).json()
    assert body["authoritative"] is False and body["flat"] is None and "orders_not_positively_read" in body["reasons"]
    assert "positions_detail" not in body and "orders_detail" not in body


def test_a_session_on_a_different_account_than_expected_is_not_authoritative(operator_key):
    broker = RouteBroker(snap())
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        body = _app().post(URL, json={"expected_account": OTHER}, headers=operator_key).json()
    assert body["authoritative"] is False and "managed_accounts_do_not_equal_the_expected_single_account" in body["reasons"]
    assert OTHER not in str(body)


def test_the_route_fails_closed_without_a_configured_operator_key_or_with_the_wrong_one(monkeypatch):
    from app.core.config import settings
    broker = RouteBroker(snap())
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        monkeypatch.setattr(settings, "secret_key", "")
        assert _app().post(URL, json={"expected_account": ACCT}).status_code == 503            # not skipped when the key is unset
        assert _app().post(URL, json={"expected_account": ACCT}, headers={"X-Api-Key": ""}).status_code == 503
        monkeypatch.setattr(settings, "secret_key", "operator-key")
        assert _app().post(URL, json={"expected_account": ACCT}).status_code == 403
        assert _app().post(URL, json={"expected_account": ACCT}, headers={"X-Api-Key": "tenant-session"}).status_code == 403


def test_the_account_is_never_a_url_parameter():
    res = _app().get(URL, params={"expected_account": ACCT})
    assert res.status_code == 405
    from app.api.routes import risk
    assert [r.methods for r in risk.router.routes if getattr(r, "path", "") == "/reconciliation/authoritative"] == [{"POST"}]


@pytest.mark.parametrize("account", ["U1234567", "DU", "live", "DUx"])
def test_the_route_refuses_anything_but_a_paper_account(operator_key, account):
    res = _app().post(URL, json={"expected_account": account}, headers=operator_key)
    assert res.status_code == 422




def test_a_server_side_pinned_account_is_used_and_a_different_supplied_account_is_refused(monkeypatch, operator_key):
    from app.core.config import settings
    monkeypatch.setattr(settings, "reconciliation_expected_account", ACCT)
    broker = RouteBroker(snap())
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        ok = _app().post(URL, json={}, headers=operator_key)                                       # no account supplied: the pin is used
        same = _app().post(URL, json={"expected_account": ACCT}, headers=operator_key)
        other = _app().post(URL, json={"expected_account": OTHER}, headers=operator_key)
    assert ok.status_code == 200 and ok.json()["authoritative"] is True and same.status_code == 200
    assert other.status_code == 422 and other.json()["detail"]["error_code"] == "expected_account_differs_from_the_pinned_account"


def test_an_unpinned_deployment_requires_the_operator_to_supply_a_paper_account(monkeypatch, operator_key):
    from app.core.config import settings
    monkeypatch.setattr(settings, "reconciliation_expected_account", "")
    assert _app().post(URL, json={}, headers=operator_key).status_code == 422


def test_a_pinned_value_that_is_not_a_paper_account_is_refused(monkeypatch, operator_key):
    from app.core.config import settings
    monkeypatch.setattr(settings, "reconciliation_expected_account", "U1234567")
    assert _app().post(URL, json={}, headers=operator_key).status_code == 422


def test_cancelled_read_cannot_be_reused_on_same_session():
    async def go():
        c = client(FakeIB())
        async def interrupted():
            raise asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await c._ib_read("openOrders", interrupted)
        with pytest.raises(ConnectionError):
            await c._ib_read("openOrders", c.ib.reqAllOpenOrdersAsync, authoritative=True)
        assert c.ib.calls == []
    asyncio.run(go())


@pytest.mark.parametrize("case", ["scheduled", "missing_status", "held", "wrong_identity", "changed_remaining", "no_end"])
def test_reused_ib_trade_cannot_hide_wire_restrictions_or_status(case):
    from ib_insync import IB, OrderState
    ib = IB()
    ib.isConnected = lambda: True
    ib.managedAccounts = lambda: [ACCT]
    ib.reqPositionsAsync = AsyncMock(return_value=[ib_position(qty=100)])
    w = ib.wrapper
    old = _real_trade()
    old.order.clientId = 1
    w.openOrder(3, old.contract, old.order, OrderState(status="Submitted"))
    w.orderStatus(3, "Submitted", 0, 100, 0, 33, 0, 0, 1, "", 0)
    original = (w.openOrder, w.orderStatus, w.openOrderEnd)

    async def response():
        result = w.startReq("openOrders")
        fresh = _real_trade()
        fresh.order.clientId = 1
        if case == "scheduled":
            fresh.order.tif = "GTD"
            fresh.order.activeStartTime = "20300101 09:30:00"
            fresh.order.goodTillDate = "20310101 09:30:00"
        w.openOrder(3, fresh.contract, fresh.order, OrderState(status="Submitted"))
        if case != "missing_status":
            w.orderStatus(3, "Submitted", 0, 50 if case == "changed_remaining" else 100, 0,
                          99 if case == "wrong_identity" else 33, 0, 0, 1, "locate" if case == "held" else "", 0)
        if case == "no_end":
            return [old]
        w.openOrderEnd()
        return await result

    ib.reqAllOpenOrdersAsync = response
    snapshot = read(ib)
    assert original == (w.openOrder, w.orderStatus, w.openOrderEnd)
    verdict = ar.assess(snapshot, ACCT)
    if case in ("missing_status", "wrong_identity", "no_end"):
        assert not verdict.authoritative and verdict.flat is None
    else:
        assert verdict.authoritative and verdict.unprotected_positions
        if case == "scheduled":
            assert snapshot["orders"][0]["active_start_time"] == "20300101 09:30:00"


def test_the_route_carries_the_protection_limits_and_never_a_verified_claim(monkeypatch, operator_key):
    broker = RouteBroker(snap([pos()], [order()]))
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        body = _app().post(URL, json={"expected_account": ACCT}, headers=operator_key).json()
    assert body["full_protection_verified"] is False and body["cover_observed_unverified"][0]["symbol"] == "AAA"
    assert "scheduled_activation_window_not_observable" in body["protection_limits"] and body["unprotected_positions"] == []


@pytest.mark.parametrize("account", ["DU1234567", "DUA123456", "DUH1"])
def test_paper_accounts_with_or_without_a_letter_are_accepted(account):
    assert ar.is_paper_account(account)


@pytest.mark.parametrize("account", ["DUAB1234", "DUA", "DUa123456", "DU12A456", "DFA123456", "UA123456", "DUA123456\n", "DUÀ123456"])
def test_other_shapes_are_still_not_paper_accounts(account):
    assert not ar.is_paper_account(account)


def test_a_lettered_paper_account_gives_an_authoritative_verdict_with_a_digit_suffix():
    account = "DUA123456"
    text = json.dumps(snap([pos()], [order(perm_id=11)])).replace(ACCT, account)
    v = ar.assess(json.loads(text), account)
    assert v.authoritative, v.reasons
    assert v.account_suffix == "3456"


def test_a_real_resting_bracket_stop_counts_as_observed_cover():
    """Field values read from the paper account on 2026-12-23: a plain STP waiting for its price, with IBKR's echoes."""
    real = order(perm_id=11, status="PreSubmitted", why_held="trigger", trail_stop_price=8.5, oca_group="g", oca_type=3)
    v = ar.assess(snap([pos()], [real]), ACCT)
    assert v.authoritative and v.unprotected_positions == [] and v.ignored_protective_orders == 0


@pytest.mark.parametrize("raw,read_as", [("None", None), ("", None), ("TRAIL", "TRAIL")])
def test_the_adapter_reads_the_literal_none_adjustment_as_no_adjustment(raw, read_as):
    trade = ib_trade()
    trade.order.adjustedOrderType = raw
    result = read(FakeIB(positions=[ib_position()], trades=[trade]))
    assert result["orders"][0]["adjusted_order_type"] == read_as
    assert bool(ar.assess(result, ACCT).unprotected_positions) is (read_as is not None)
