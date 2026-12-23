"""Protective-stop attestation: the only way "cover observed" can become "attested protected", and every way it cannot."""
from __future__ import annotations

import copy
import pathlib
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.broker import write_guard as wg
from app.services import authoritative_reconciliation as ar
from app.services import protective_stop_attestation as psa
from test_authoritative_reconciliation import ACCT, RouteBroker, URL, _app, operator_key, order, pos, snap  # noqa: F401

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
APP = pathlib.Path(__file__).resolve().parents[1] / "app"


def covered(extra_orders=(), extra_positions=()):
    s = snap([pos(), *extra_positions], [order(perm_id=11), *extra_orders])
    v = ar.assess(s, ACCT)
    assert v.authoritative and not v.unprotected_positions
    return s, v


def att(v, perm_ids=(11,), **over):
    a = {"fingerprint": v.fingerprint, "attested_at": "2026-12-20T11:55:00Z", "attested_by": "owner",
         "orders": [{"perm_id": p, "transmitted": True, "no_active_time_window": True} for p in perm_ids]}
    a.update(over)
    return a


def verify(s, v, a, now=NOW):
    return psa.verify(s, v, ACCT, a, now)


def test_a_matching_fresh_complete_attestation_is_the_only_path_to_attested_protected():
    s, v = covered()
    out = verify(s, v, att(v))
    assert out["status"] == "attested_protected" and out["basis"] == psa.BASIS and out["reasons"] == []
    assert out["attested_by"] == "owner" and "person_attested_not_observed" in out["limits"]
    assert v.as_dict()["full_protection_verified"] is False          # the reconciliation verdict never changes


def test_without_an_attestation_cover_stays_observed_unverified():
    s, v = covered()
    assert verify(s, v, None) == {"status": "cover_observed_unverified", "basis": psa.BASIS, "reasons": ["no_attestation"],
                                  "point_in_time": True}


def test_the_checklist_lists_exactly_the_counted_cover_orders():
    s, v = covered(extra_orders=[order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0),   # not a stop
                                 order(perm_id=13, order_id=3, status="Inactive"),                                 # not active
                                 order(perm_id=14, order_id=4, tif="GTD", good_till_date="20271231")])             # restricted
    c = psa.checklist(s, v, ACCT)
    assert c["available"] and [o["perm_id"] for o in c["orders"]] == [11] and c["fingerprint"] == v.fingerprint
    assert c["confirm_each"] == ["transmitted", "no_active_time_window"]
    # an attestation that includes an uncounted order is refused
    out = verify(s, v, att(v, perm_ids=(11, 12)))
    assert out["status"] == "cover_observed_unverified" and "attested_order_is_not_a_cover_order" in out["reasons"]


def test_the_checklist_is_empty_for_a_non_authoritative_snapshot():
    v = ar.assess(snap([pos()], [], connected=False), ACCT)
    assert not v.authoritative
    assert psa.checklist(None, v, ACCT) == {"available": False, "reason": "snapshot_not_authoritative", "orders": []}
    assert verify(None, v, att(ar.assess(snap(), ACCT)))["status"] == "not_authoritative"


def test_any_change_to_the_account_invalidates_the_attestation():
    s, v = covered()
    a = att(v)
    for changed in (snap([pos(qty=101.0)], [order(perm_id=11, remaining=101.0, qty=101.0)]),
                    snap([pos()], [order(perm_id=11, stop_price=8.5)]),
                    snap([pos(), pos("BBB", con_id=2)], [order(perm_id=11), order("BBB", con_id=2, perm_id=21, order_id=2)])):
        v2 = ar.assess(changed, ACCT)
        out = verify(changed, v2, a)
        assert out["status"] == "cover_observed_unverified", changed
        assert "attestation_is_for_a_different_snapshot" in out["reasons"]


@pytest.mark.parametrize("mutate,reason", [
    (lambda a: a.update(attested_at="2026-12-20T11:44:59Z"), "attestation_stale"),
    (lambda a: a.update(attested_at="2026-12-20T12:01:01Z"), "attestation_from_the_future"),
    (lambda a: a.update(orders=[]), "attestation_orders_malformed"),
])
def test_stale_future_and_empty_attestations_are_refused(mutate, reason):
    s, v = covered()
    a = att(v)
    mutate(a)
    out = verify(s, v, a)
    assert out["status"] == "cover_observed_unverified" and reason in out["reasons"]


@pytest.mark.parametrize("bad", [
    "not a dict", [], {}, {"fingerprint": "x"}, 5,
    {"fingerprint": "0" * 64, "attested_at": "2026-12-20T11:55:00Z", "attested_by": "o", "orders": [], "extra": 1},
])
def test_malformed_attestation_shapes_are_refused(bad):
    s, v = covered()
    out = verify(s, v, bad)
    assert out["status"] == "cover_observed_unverified" and out["reasons"]


@pytest.mark.parametrize("field,value", [
    ("fingerprint", "ABC"), ("fingerprint", None), ("attested_by", ""), ("attested_by", " x"), ("attested_by", "x" * 65),
    ("attested_by", 5), ("attested_at", "2026-12-20 11:55:00"), ("attested_at", "2026-12-20T11:55:00+00:00"),
    ("attested_at", "2026-13-40T11:55:00Z"), ("attested_at", 12345),
])
def test_attestation_fields_are_validated_exactly(field, value):
    s, v = covered()
    out = verify(s, v, att(v, **{field: value}))
    assert out["status"] == "cover_observed_unverified" and out["reasons"]


@pytest.mark.parametrize("entry", [
    {"perm_id": 11, "transmitted": False, "no_active_time_window": True},
    {"perm_id": 11, "transmitted": True, "no_active_time_window": False},
    {"perm_id": 11, "transmitted": "yes", "no_active_time_window": True},
    {"perm_id": 11, "transmitted": 1, "no_active_time_window": True},
    {"perm_id": True, "transmitted": True, "no_active_time_window": True},
    {"perm_id": "11", "transmitted": True, "no_active_time_window": True},
    {"perm_id": 0, "transmitted": True, "no_active_time_window": True},
    {"perm_id": 11, "transmitted": True},
    {"perm_id": 11, "transmitted": True, "no_active_time_window": True, "note": "x"},
    "11",
])
def test_each_attested_order_must_confirm_both_properties_as_boolean_true(entry):
    s, v = covered()
    a = att(v)
    a["orders"] = [entry]
    out = verify(s, v, a)
    assert out["status"] == "cover_observed_unverified" and "attestation_order_entry_malformed" in out["reasons"]


def test_duplicate_attested_perm_ids_are_refused():
    s, v = covered()
    out = verify(s, v, att(v, perm_ids=(11, 11)))
    assert out["status"] == "cover_observed_unverified"


def test_a_cover_order_without_a_perm_id_cannot_be_attested():
    s = snap([pos()], [order(perm_id=0)])
    v = ar.assess(s, ACCT)
    assert v.authoritative and not v.unprotected_positions
    out = verify(s, v, att(v, perm_ids=(1,)))
    assert out["status"] == "cover_observed_unverified" and "cover_order_without_perm_id" in out["reasons"]


def test_two_cover_orders_both_need_attesting():
    s = snap([pos(), pos("BBB", con_id=2)], [order(perm_id=11), order("BBB", con_id=2, perm_id=21, order_id=2)])
    v = ar.assess(s, ACCT)
    out = verify(s, v, att(v, perm_ids=(11,)))
    assert out["status"] == "cover_observed_unverified" and "cover_order_not_attested" in out["reasons"]
    assert verify(s, v, att(v, perm_ids=(11, 21)))["status"] == "attested_protected"


def test_an_under_covered_position_is_never_rescued_by_an_attestation():
    s = snap([pos(qty=100.0)], [order(perm_id=11, qty=40.0)])
    v = ar.assess(s, ACCT)
    assert v.unprotected_positions
    out = verify(s, v, att(v))
    assert out["status"] == "unprotected" and out["reasons"] == ["observed_cover_insufficient"]


def test_flat_account_has_no_positions_status():
    s = snap()
    v = ar.assess(s, ACCT)
    assert verify(s, v, None)["status"] == "no_positions"


def test_a_naive_or_missing_clock_refuses():
    s, v = covered()
    assert "clock_unavailable" in verify(s, v, att(v), now=datetime(2026, 12, 20, 12, 0, 0))["reasons"]
    assert "clock_unavailable" in verify(s, v, att(v), now=None)["reasons"]


def test_hostile_input_never_raises():
    s, v = covered()
    for a in (att(v, orders=[{"perm_id": 2**80, "transmitted": True, "no_active_time_window": True}]), {"orders": object()}, att(v, orders=None)):
        assert verify(s, v, a)["status"] == "cover_observed_unverified"
    broken = copy.deepcopy(s)
    broken["orders"] = None
    assert verify(broken, v, att(v))["status"] == "cover_observed_unverified"
    assert psa.checklist(broken, v, ACCT)["available"] is False


def test_oca_group_spanning_contracts_is_not_cover_and_not_checklisted():
    s = snap([pos(), pos("BBB", con_id=2)], [order(perm_id=11, oca_group="g"), order("BBB", con_id=2, perm_id=21, order_id=2, oca_group="g")])
    v = ar.assess(s, ACCT)
    assert v.unprotected_positions and psa.cover_orders(s, ACCT) == []


def test_the_module_cannot_reach_the_broker():
    import ast
    tree = ast.parse((APP / "services" / "protective_stop_attestation.py").read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert imported == {"__future__", "re", "datetime", "typing", "app.services"}, imported
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not [n for n in names if n.lower().startswith(("place", "cancel", "get_broker", "open", "read_account"))], names


def test_no_application_code_can_set_an_activation_window_or_hold_a_resting_stop():
    """The static half of the story: the app never *creates* the unobservable properties. A new use must be reviewed."""
    allowed_reads = {"app/broker/ibkr_client.py", "app/services/authoritative_reconciliation.py", "app/services/paper_commissioning_evidence.py",
                     "app/services/protective_stop_attestation.py"}
    hits = []
    for path in APP.rglob("*.py"):
        rel = str(path.relative_to(APP.parent))
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"activeStartTime|activeStopTime", line) and not re.search(r"getattr\(|^\s*#", line) and rel not in allowed_reads:
                hits.append((rel, n))
    assert hits == [], hits
    client = (APP / "broker" / "ibkr_client.py").read_text()
    assert not re.search(r"\.activeStartTime\s*=|\.activeStopTime\s*=", client)
    # transmit=False appears only on the bracket parent, which the last child releases.
    assert [l.strip() for l in client.splitlines() if "transmit = False" in l] == ["parent.transmit = False   # hold until all children are queued"]


# ── the route ───────────────────────────────────────────────────────────────

def test_the_route_returns_a_checklist_and_judges_an_attestation_without_touching_the_broker(monkeypatch, operator_key):
    monkeypatch.setenv(wg.ENV_FLAG, "false")
    s, v = covered()
    broker = RouteBroker(s)
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        first = _app().post(URL, json={"expected_account": ACCT}, headers=operator_key)
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["checklist"]["available"] and [o["perm_id"] for o in body["checklist"]["orders"]] == [11]
        assert body["protection"]["status"] == "cover_observed_unverified" and body["full_protection_verified"] is False
        good = {"fingerprint": body["fingerprint"], "attested_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "attested_by": "owner", "orders": [{"perm_id": 11, "transmitted": True, "no_active_time_window": True}]}
        second = _app().post(URL, json={"expected_account": ACCT, "attestation": good}, headers=operator_key)
        assert second.json()["protection"]["status"] == "attested_protected"
        assert second.json()["full_protection_verified"] is False
        bad = _app().post(URL, json={"expected_account": ACCT, "attestation": {**good, "fingerprint": "0" * 64}}, headers=operator_key)
        assert bad.json()["protection"]["status"] == "cover_observed_unverified"
        no_key = _app().post(URL, json={"expected_account": ACCT, "attestation": good})
        assert no_key.status_code in (401, 403)


# ── review of #353: ambiguous exit layouts, time boundaries, documented limits ──────────────────────────────────────────

def refused(s, perm_ids):
    v = ar.assess(s, ACCT)
    out = verify(s, v, att(v, perm_ids=perm_ids))
    assert out["status"] == "cover_observed_unverified", out
    return v, out


def test_a_one_share_order_in_the_same_oca_group_can_cancel_the_stop_so_it_is_never_attested():
    # 100 long; a 100-share stop and a 1-share stop in one cancel-on-fill OCA group: the 1-share order can fill first and cancel the
    # 100-share stop. The base verdict credits 100 (max of the group) - the attestation must still refuse.
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1), order(perm_id=12, order_id=2, qty=1.0, oca_group="g", oca_type=1)])
    v, out = refused(s, (11,))
    assert not v.unprotected_positions
    assert {"ambiguous_exit_configuration", "exit_group_member_smaller_than_position"} <= set(out["reasons"])


def test_a_one_share_take_profit_in_the_same_oca_group_is_also_ambiguous_and_visible_in_the_checklist():
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1),
                       order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0, qty=1.0, oca_group="g", oca_type=1)])
    v, out = refused(s, (11,))
    assert "exit_group_member_smaller_than_position" in out["reasons"]
    exits = psa.checklist(s, v, ACCT)["positions"][0]["exit_orders"]
    assert {(e["perm_id"], e["order_type"], e["oca_group"], e["counted_as_cover"]) for e in exits} == {
        (11, "STP", "g", True), (12, "LMT", "g", False)}


def test_two_independent_full_size_stops_can_over_close_so_they_are_not_attested():
    s = snap([pos()], [order(perm_id=11), order(perm_id=12, order_id=2)])
    v, out = refused(s, (11, 12))
    assert "independent_exits_exceed_position" in out["reasons"]


def test_an_independent_full_size_take_profit_next_to_a_full_size_stop_is_ambiguous_too():
    s = snap([pos()], [order(perm_id=11), order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0)])
    v, out = refused(s, (11,))
    assert "independent_exits_exceed_position" in out["reasons"]


def test_an_inactive_closing_order_still_counts_as_possible_over_close():
    s = snap([pos()], [order(perm_id=11), order(perm_id=12, order_id=2, status="Inactive")])
    v, out = refused(s, (11,))
    assert "independent_exits_exceed_position" in out["reasons"]


def test_a_bracket_is_not_attested_because_a_parent_link_is_not_established_exclusivity():
    stop = order(perm_id=11, order_id=11, parent_id=10)
    take = order(perm_id=12, order_id=12, otype="LMT", stop_price=None, limit_price=12.0, parent_id=10)
    s = snap([pos()], [stop, take])
    v, out = refused(s, (11,))
    assert not v.unprotected_positions and "independent_exits_exceed_position" in out["reasons"]
    # the operator can simplify to a single stop, which is attestable
    only = snap([pos()], [order(perm_id=11, order_id=11, parent_id=10)])
    vo = ar.assess(only, ACCT)
    assert verify(only, vo, att(vo))["status"] == "attested_protected"


def test_an_oca_group_whose_members_are_all_full_size_is_attestable():
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1),
                       order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0, oca_group="g", oca_type=1)])
    v = ar.assess(s, ACCT)
    assert verify(s, v, att(v))["status"] == "attested_protected"


def test_an_exclusive_group_plus_an_independent_full_size_stop_can_still_over_close():
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1),
                       order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0, oca_group="g", oca_type=1),
                       order(perm_id=13, order_id=3)])
    v = ar.assess(s, ACCT)
    out = verify(s, v, att(v, perm_ids=(11, 13)))
    assert out["status"] == "cover_observed_unverified" and "independent_exits_exceed_position" in out["reasons"]


def test_an_opening_side_member_in_the_same_oca_group_can_cancel_the_stop_and_add_exposure():
    # reviewer's case: 100 long, SELL STP 100 and BUY LMT 100 in one type-1 OCA group: the BUY can fill, cancel the stop, and add exposure.
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1),
                       order(perm_id=12, order_id=2, action="BUY", otype="LMT", stop_price=None, limit_price=8.0, oca_group="g", oca_type=1)])
    v = ar.assess(s, ACCT)
    assert v.authoritative and not v.unprotected_positions
    out = verify(s, v, att(v))
    assert out["status"] == "cover_observed_unverified"
    assert "oca_group_has_member_that_is_not_a_closing_order_on_this_contract" in out["reasons"]
    assert "ambiguous_exit_configuration" in out["reasons"]


def test_a_member_on_another_contract_in_the_same_oca_group_is_refused():
    s = snap([pos(), pos("BBB", con_id=2)], [order(perm_id=11, oca_group="g", oca_type=1),
                                            order("BBB", con_id=2, perm_id=21, order_id=2, oca_group="g", oca_type=1)])
    v = ar.assess(s, ACCT)
    assert v.unprotected_positions            # the base verdict already credits no cover to a group that spans contracts
    assert verify(s, v, att(v, perm_ids=(11, 21)))["status"] == "unprotected"
    # a foreign member that is NOT a position at all (an order on a contract we do not hold) is refused for the held one too
    s2 = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1), order("ZZZ", con_id=9, perm_id=31, order_id=3, oca_group="g", oca_type=1)])
    v2 = ar.assess(s2, ACCT)
    out = verify(s2, v2, att(v2))
    assert out["status"] != "attested_protected"


@pytest.mark.parametrize("oca_type", [None, 2, 0, 99])
def test_oca_exclusivity_is_not_assumed_from_the_group_string_or_a_non_cancelling_type(oca_type):
    # the reduce-with-block type (2), unknown values and an unreported type (None) do not establish what a fill does
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=oca_type),
                       order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0, oca_group="g", oca_type=oca_type)])
    v = ar.assess(s, ACCT)
    out = verify(s, v, att(v))
    assert out["status"] == "cover_observed_unverified"
    assert {"ambiguous_exit_configuration", "oca_semantics_not_established", "independent_exits_exceed_position"} <= set(out["reasons"])


def test_a_boolean_oca_type_is_not_even_an_authoritative_snapshot():
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=True)])
    v = ar.assess(s, ACCT)
    assert not v.authoritative and verify(s, v, att(ar.assess(snap(), ACCT)))["status"] == "not_authoritative"


def test_one_member_with_a_different_oca_type_spoils_an_otherwise_exclusive_group():
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1),
                       order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0, oca_group="g", oca_type=3)])
    v = ar.assess(s, ACCT)
    assert "oca_semantics_not_established" in verify(s, v, att(v))["reasons"]


def test_a_single_member_oca_group_needs_no_semantics():
    s = snap([pos()], [order(perm_id=11, oca_group="solo", oca_type=None)])
    v = ar.assess(s, ACCT)
    assert verify(s, v, att(v))["status"] == "attested_protected"


def test_the_checklist_reports_every_oca_group_member_including_opening_side_and_other_contracts():
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1),
                       order(perm_id=12, order_id=2, action="BUY", otype="LMT", stop_price=None, limit_price=8.0, oca_group="g", oca_type=1),
                       order("ZZZ", con_id=9, perm_id=31, order_id=3, oca_group="g", oca_type=1)])
    v = ar.assess(s, ACCT)
    groups = psa.checklist(s, v, ACCT)["positions"][0]["oca_groups"]
    assert {(m["perm_id"], m["con_id"], m["action"]) for m in groups["g"]} == {(11, 1, "SELL"), (12, 1, "BUY"), (31, 9, "SELL")}


def test_a_short_position_uses_the_buy_side_for_exits():
    s = snap([pos(qty=-100.0)], [order(action="BUY", perm_id=11), order(action="BUY", perm_id=12, order_id=2, qty=1.0, oca_group="g"),
                                 order(action="BUY", perm_id=13, order_id=3, oca_group="g")])
    v = ar.assess(s, ACCT)
    out = verify(s, v, att(v, perm_ids=(11, 13)))
    assert out["status"] == "cover_observed_unverified"
    assert "independent_exits_exceed_position" in out["reasons"] or "exit_group_member_smaller_than_position" in out["reasons"]


def test_exits_on_other_contracts_or_the_opening_side_are_not_exit_orders_for_this_position():
    s = snap([pos(), pos("BBB", con_id=2)], [order(perm_id=11), order("BBB", con_id=2, perm_id=21, order_id=2),
                                            order(perm_id=12, order_id=3, action="BUY", qty=500.0, otype="LMT", stop_price=None, limit_price=8.0)])
    v = ar.assess(s, ACCT)
    assert verify(s, v, att(v, perm_ids=(11, 21)))["status"] == "attested_protected"


def test_the_checklist_and_a_positive_result_state_the_limits_and_open_blockers():
    s, v = covered()
    c = psa.checklist(s, v, ACCT)
    assert set(psa.LIMITS) <= set(c["limits"]) and set(psa.UNRESOLVED_BLOCKERS) <= set(c["open_blockers"])
    out = verify(s, v, att(v))
    assert out["status"] == "attested_protected" and set(psa.LIMITS) <= set(out["limits"])
    assert "attested_by_is_not_authenticated" in out["limits"]
    assert "fingerprint_cannot_detect_changes_to_unobservable_fields" in out["limits"]
    assert "cross_session_order_visibility_and_perm_id_continuity_unverified" in out["open_blockers"]


def test_the_time_boundaries_are_exact_and_match_the_documentation():
    s, v = covered()
    doc = psa.__doc__
    assert "60 seconds ahead" in doc and "15 minutes old" in doc
    stamp = lambda dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    # exactly 15:00 old is accepted, one second more is not
    assert verify(s, v, att(v, attested_at=stamp(NOW - psa.MAX_AGE)))["status"] == "attested_protected"
    assert "attestation_stale" in verify(s, v, att(v, attested_at=stamp(NOW - psa.MAX_AGE - timedelta(seconds=1))))["reasons"]
    # exactly 60 s ahead (clock skew allowance) is accepted, 61 s is not
    assert verify(s, v, att(v, attested_at=stamp(NOW + psa.MAX_FUTURE)))["status"] == "attested_protected"
    assert "attestation_from_the_future" in verify(s, v, att(v, attested_at=stamp(NOW + psa.MAX_FUTURE + timedelta(seconds=1))))["reasons"]
    assert psa.MAX_FUTURE == timedelta(seconds=60) and psa.MAX_AGE == timedelta(minutes=15)


def test_the_documentation_names_what_a_fingerprint_match_cannot_show():
    doc = psa.__doc__
    for phrase in ("cannot detect a later change to the", "unobservable properties", "fresh\noperator inspection is required at each handover",
                   "not authenticated", "cross-session", "do not rely on this for production"):
        assert phrase in doc or phrase.replace("\n", " ") in doc.replace("\n", " "), phrase


# ── review round 3 on #353: cutover limitations are recorded, not cleared ────────────────────────────────────────────────

def test_partial_fill_and_scope_limits_are_in_every_checklist_and_positive_result():
    s, v = covered()
    for limits in (psa.checklist(s, v, ACCT)["limits"], verify(s, v, att(v))["limits"]):
        for name in ("oca_partial_fill_can_cancel_remaining_members_including_the_stop",
                     "unrelated_opening_and_orphan_orders_are_reported_not_refused", "attested_protected_is_not_a_cutover_go"):
            assert name in limits
    for phrase in ("OCA PARTIAL FILLS", "even when one member is only partially filled", "not a cutover go", "never authorises cancelling or modifying"):
        assert phrase in " ".join(psa.__doc__.split()) or phrase in psa.__doc__, phrase


def test_an_independent_opening_order_is_reported_but_does_not_refuse_the_attestation():
    # the existing behaviour is deliberate (the cutover gate, not this tool, must refuse it); it must at least be visible
    s = snap([pos()], [order(perm_id=11), order(perm_id=12, order_id=2, action="BUY", qty=500.0, otype="LMT", stop_price=None, limit_price=8.0),
                       order("ORPH", con_id=9, perm_id=31, order_id=3)])
    v = ar.assess(s, ACCT)
    out = verify(s, v, att(v))
    assert out["status"] == "attested_protected"
    assert out["cutover_observations"] == {"resting_orders_not_closing_a_held_position": 2, "multi_order_oca_groups": 0, "not_a_cutover_go": True}
    assert psa.checklist(s, v, ACCT)["cutover_observations"]["resting_orders_not_closing_a_held_position"] == 2


def test_multi_order_oca_groups_are_counted_in_the_observations():
    s = snap([pos()], [order(perm_id=11, oca_group="g", oca_type=1),
                       order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0, oca_group="g", oca_type=1)])
    assert psa.cutover_observations(s)["multi_order_oca_groups"] == 1
    assert psa.cutover_observations(snap([pos()], [order(perm_id=11)])) == {
        "resting_orders_not_closing_a_held_position": 0, "multi_order_oca_groups": 0, "not_a_cutover_go": True}


def test_the_operator_sheet_records_the_partial_fill_limit_and_that_no_order_may_be_changed_to_achieve_a_gate():
    sheet = (pathlib.Path(__file__).resolve().parents[2] / "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md").read_text()
    flat = " ".join(sheet.split())
    for phrase in ("OCA partial fills", "even when one member is only partially filled", "not** a cutover go", "cutover_observations",
                   "no cancellation or modification is authorised", "Cross-session order visibility", "owner's separate approvals"):
        assert phrase in flat, phrase


def test_a_type_3_bracket_is_attestable_only_when_both_members_cover_the_position():
    def layout(tp_qty):
        return snap([pos()], [order(perm_id=11, oca_group="g", oca_type=3),
                              order(perm_id=12, order_id=2, otype="LMT", stop_price=None, limit_price=12.0, qty=tp_qty, oca_group="g", oca_type=3)])
    s = layout(100.0)
    v = ar.assess(s, ACCT)
    out = verify(s, v, att(v))
    assert out["status"] == "attested_protected" and "oca_type_3_does_not_block_simultaneous_fills" in out["limits"]
    s = layout(1.0)
    v = ar.assess(s, ACCT)
    assert "exit_group_member_smaller_than_position" in verify(s, v, att(v))["reasons"]
