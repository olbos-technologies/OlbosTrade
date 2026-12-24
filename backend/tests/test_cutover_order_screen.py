import copy
import unittest

from app.services.cutover_order_screen import screen, screen_pair
from test_authoritative_reconciliation import ACCT, order, pos, snap


CLEAN = [
    snap(),
    snap([pos()], [order()]),
    snap([pos(qty=-100)], [order(action="BUY")]),
    snap([pos(), pos("BBB", qty=50, con_id=2)],
         [order(), order("BBB", qty=50, con_id=2, order_id=2, perm_id=12)]),
]

def pair(tp=None, stop=None, extra=(), positions=None):
    """The real layout on the paper account (2026-12-23): a stop and a take-profit in one type-3 group."""
    s = dict(status="PreSubmitted", why_held="trigger", trail_stop_price=8.5, right="?", oca_group="g", oca_type=3)
    t = dict(otype="LMT", status="PreSubmitted", right="?", stop_price=None, limit_price=12.0, order_id=2, perm_id=12, oca_group="g", oca_type=3)
    return snap(positions or [pos()], [order(**{**s, **(stop or {})}), order(**{**t, **(tp or {})}), *extra])


CLEAN.append(pair())

REFUSALS = [
    (pair(stop={"right": "C"}), "contract_metadata_mismatch"),
    (pair(stop={"symbol": "OTHER"}), "contract_metadata_mismatch"),
    (snap([pos(sec="OPT")], [order(sec="OPT", right="P")]), "contract_metadata_mismatch"),
    (pair(tp={"oca_type": 1}, stop={"oca_type": 1}), "linked_order_not_supported"),
    (pair(tp={"oca_type": 1}), "linked_order_not_supported"),
    (pair(tp={"oca_group": "other"}), "linked_order_not_supported"),
    (pair(tp={"oca_group": None}, stop={"oca_group": None}), "linked_order_not_supported"),
    (pair(tp={"parent_id": 9}), "linked_order_not_supported"),
    (pair(tp={"qty": 50}), "stop_remaining_not_exact_position_size"),
    (pair(tp={"qty": 200, "remaining": 100}), "stop_partially_filled"),
    (pair(tp={"action": "BUY"}), "exposure_increasing_order"),
    (pair(tp={"tif": "DAY"}), "non_gtc_order"),
    (pair(tp={"limit_price": None}), "order_not_observed_active_plain_stop"),
    (pair(tp={"conditions_count": 1}), "order_not_observed_active_plain_stop"),
    (pair(tp={"good_after_time": "20270101 09:30:00"}), "order_not_observed_active_plain_stop"),
    (pair(tp={"status": "Inactive"}), "order_not_observed_active_plain_stop"),
    (pair(tp={"otype": "MKT"}), "order_not_observed_active_plain_stop"),
    (pair(stop={"why_held": "child,trigger"}), "order_not_observed_active_plain_stop"),
    (pair(extra=[order(otype="LMT", stop_price=None, limit_price=13.0, order_id=3, perm_id=13, oca_group="g", oca_type=3)]),
     "not_exactly_one_stop_per_position"),
    (pair(positions=[pos(), pos("BBB", con_id=2)],
          extra=[order("BBB", con_id=2, order_id=3, perm_id=13, oca_group="g", oca_type=3)]), "linked_order_not_supported"),
    (snap([pos()], [order(otype="LMT", stop_price=None, limit_price=12.0)]), "not_exactly_one_stop_per_position"),
    (snap([pos(qty=50)], [order(qty=100, remaining=50)]), "stop_partially_filled"),
    (snap([pos(qty=1, sec="OPT")], [order(qty=2, remaining=1, sec="OPT")]), "stop_partially_filled"),
    (snap([pos(), pos("BBB", con_id=2)], [order(), order("BBB", con_id=2, order_id=2)]), "snapshot_not_authoritative"),
    (snap([pos(), pos("BBB", con_id=2)], [order()]), "not_exactly_one_stop_per_position"),
    (snap([pos()], [order()], orders_source="cached"), "snapshot_not_authoritative"),
    (snap([pos()], []), "not_exactly_one_stop_per_position"),
    (snap([pos()], [order(), order(action="BUY", otype="LMT", order_id=2, perm_id=12)]), "exposure_increasing_order"),
    (snap([], [order()]), "orphan_resting_order"),
    (snap([pos()], [order("OTHER")]), "contract_metadata_mismatch"),
    (snap([pos(sec="OPT")], [order(sec="OPT", strike=105.0)]), "contract_metadata_mismatch"),
    (snap([pos()], [order(oca_group="g", oca_type=1)]), "linked_order_not_supported"),
    (snap([pos()], [order(parent_id=10)]), "linked_order_not_supported"),
    (snap([pos()], [order(), order(order_id=2, perm_id=12)]), "not_exactly_one_stop_per_position"),
    (snap([pos()], [order(tif="DAY")]), "non_gtc_order"),
    (snap([pos()], [order(perm_id=0)]), "stable_perm_id_missing"),
    (snap([pos()], [order(transmit=False)]), "transmission_not_confirmed"),
    (snap([pos()], [order(qty=101)]), "stop_remaining_not_exact_position_size"),
    (snap([pos()], [order(qty=99.9999999999)]), "stop_remaining_not_exact_position_size"),
    (snap([pos()], [order(status="Inactive")]), "order_not_observed_active_plain_stop"),
    (snap([pos()], [order(otype="STP LMT")]), "order_not_observed_active_plain_stop"),
    (snap([pos()], [order(conditions_count=1)]), "order_not_observed_active_plain_stop"),
    (snap([pos()], [order(active_start_time="20270101 09:30:00")]), "order_not_observed_active_plain_stop"),
    (snap([pos()], [order(qty=0)]), "stop_remaining_not_exact_position_size"),
    (snap([pos()], [order()], connected=False), "snapshot_not_authoritative"),
    (None, "snapshot_not_authoritative"),
]

class CutoverOrderScreenTests(unittest.TestCase):
    def test_clean_observation_is_never_authority(self):
        for i, s in enumerate(CLEAN):
            with self.subTest(case=i):
                out = screen(s, ACCT)
                self.assertIs(out["observation_passed"], True)
                self.assertIs(out["cutover_authorized"], False)
                self.assertEqual(out["reasons"], [])
                self.assertEqual(len(out["fingerprint"]), 64)
                self.assertRegex(out["fingerprint"], r"^[0-9a-f]{64}$")

    def test_fail_closed_without_broker_mutation(self):
        for s, reason in REFUSALS:
            with self.subTest(reason=reason):
                out = screen(s, ACCT)
                self.assertIs(out["observation_passed"], False)
                self.assertIs(out["cutover_authorized"], False)
                self.assertIn(reason, out["reasons"])
                self.assertNotIn(ACCT, str(out))

    def test_wrong_expected_account_refuses(self):
        self.assertIs(screen(snap(), "DU111111")["observation_passed"], False)

    def test_duplicate_perm_ids_are_refused_by_authoritative_validator(self):
        s = snap([pos(), pos("BBB", con_id=2)],
                 [order(), order("BBB", con_id=2, order_id=2)])
        out = screen(s, ACCT)
        self.assertFalse(out["observation_passed"])
        self.assertIsNone(out["fingerprint"])

    def test_pair_requires_both_passing_and_same_fingerprint(self):
        s = snap([pos()], [order()])
        expected = screen(s, ACCT)
        good = screen_pair(s, copy.deepcopy(s), ACCT)
        self.assertTrue(good["observation_passed"])
        self.assertFalse(good["cutover_authorized"])
        self.assertEqual(good["fingerprint"], expected["fingerprint"])
        wrong = snap([pos()], [order(stop_price=8)])
        for x, y in [(s, wrong), (s, snap()), (s, s),
                     (s, snap([pos()], [])), (None, s), (s, None)]:
            with self.subTest(x=x is s, y=y is s):
                out = screen_pair(x, y, ACCT)
                self.assertFalse(out["observation_passed"])
                self.assertFalse(out["cutover_authorized"])
                self.assertIsNone(out["fingerprint"])
                self.assertNotIn(ACCT, str(out))
