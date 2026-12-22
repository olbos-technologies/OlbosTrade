"""Isolated fake-host transaction tests. No kernel or Docker operations."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_compatibility_plan as planner
import ibkr_compatibility_transaction as tx
import ibkr_bridge_layout as layout
from test_ibkr_compatibility_plan import fixture, BASE

NOW = 1800000000
WANT = ("a"*64, "b"*64)
OLD = ("c"*64, None)


class Host:
    def __init__(self):
        self.plan = planner.prepare(**fixture())
        self.canonical = "-N " + layout.CHAIN + "\n" + "".join(
            "-A " + layout.CHAIN + " " + " ".join(r) + "\n" for r in self.plan.owned_rules)
        self.sealed = tx.sealed_digest(self.plan, self.canonical)
        self.approval = (tx.activation_digest(self.sealed, WANT, NOW + 60), NOW + 60)
        self.filter = BASE
        self.guards = OLD
        self.quarantined = True
        self.recontain_ok = True
        self.guard_ok = True
        self.restore_ok = True
        self.fail_stage = None
        self.fail_after_effect = False
        self.drift_stage = None
        self.expire_stage = None
        self.lose_quarantine_stage = None
        self.inverse_failure = False
        self.calls = []
        self.stage = 0

    def bound_digest(self): return self.sealed
    def quarantine_verified(self): return self.quarantined
    def recontain(self):
        self.calls.append("recontain")
        self.quarantined = self.recontain_ok
        return self.recontain_ok
    def activation(self): return self.approval
    def filter_snapshot(self): return self.filter
    def guard_snapshot(self): return "prior-owned-table-snapshot"
    def guard_fingerprints(self): return self.guards
    def apply_guards(self, plan):
        self.calls.append("apply_guards")
        self.guards = WANT if self.guard_ok else (WANT[0], OLD[1])
        return self.guard_ok
    def restore_guards(self, snapshot, prior, want):
        self.calls.append("restore_guards")
        if not self.restore_ok:
            return False
        self.guards = prior
        return True

    def _snapshot(self):
        lines = BASE.splitlines()
        if self.stage:
            lines.insert(lines.index("-N UFW") + 1, "-N " + layout.CHAIN)
            lines.extend(self.canonical.splitlines()[1:min(self.stage, 4)])
        if self.stage == 5:
            lines.insert(lines.index("-A DOCKER-USER -i unrelated -j RETURN"), layout.HOOK)
        self.filter = "\n".join(lines) + "\n"

    def filter_op(self, argv):
        self.calls.append(argv)
        pairs = tx._operations(self.plan)
        if self.stage < 5 and argv == pairs[self.stage][0]:
            target = self.stage + 1
            if self.fail_stage == target and not self.fail_after_effect:
                return False
            self.stage = target
            self._snapshot()
            if self.drift_stage == target:
                self.filter += "-A UFW -j ACCEPT\n"
            if self.expire_stage == target:
                self.approval = ("0"*64, NOW - 1)
            if self.lose_quarantine_stage == target:
                self.quarantined = False
            return self.fail_stage != target
        if self.stage > 0 and argv == pairs[self.stage - 1][1]:
            if self.inverse_failure:
                return False
            self.stage -= 1
            self._snapshot()
            return True
        raise AssertionError("unexpected operation")

    def run(self, enabled=True):
        return tx.install(self, self.plan, self.canonical, WANT,
                          enabled=enabled, clock=lambda: NOW)


class TransactionTests(unittest.TestCase):
    def test_default_refuses_without_any_calls(self):
        h = Host()
        self.assertFalse(tx.INSTALL_ENABLED)
        self.assertEqual(h.run(None).status, "refused")
        self.assertEqual(h.calls, [])

    def test_success_keeps_quarantine_and_exact_child(self):
        h = Host()
        result = h.run()
        self.assertEqual(result.status, "verified_quarantined")
        self.assertEqual((result.sealed, result.activation, result.guard_fingerprints),
                         (h.sealed, h.approval, WANT))
        self.assertTrue(h.quarantined)
        self.assertEqual(h.guards, WANT)
        self.assertEqual(tx._stage(h.plan, h.canonical, h.filter), 5)
        self.assertEqual(h.calls, ["apply_guards", *[x[0] for x in tx._operations(h.plan)]])

    def test_every_partial_stage_recovers_before_or_after_effect(self):
        for stage in range(1, 6):
            for after in (False, True):
                with self.subTest(stage=stage, after=after):
                    h = Host()
                    h.fail_stage, h.fail_after_effect = stage, after
                    result = h.run()
                    self.assertEqual(result.status, "rolled_back_quarantined")
                    self.assertEqual((result.sealed, result.activation, result.guard_fingerprints), (None, None, None))
                    self.assertEqual((h.filter, h.guards), (BASE, OLD))
                    self.assertTrue(h.quarantined)

    def test_guard_partial_failure_recovers_without_filter_mutation(self):
        h = Host()
        h.guard_ok = False
        self.assertEqual(h.run().status, "rolled_back_quarantined")
        self.assertEqual(h.calls, ["apply_guards", "restore_guards"])

    def test_unrelated_drift_does_not_touch_filter_again(self):
        h = Host()
        h.drift_stage = 3
        self.assertEqual(h.run().status, "rollback_unverified")
        self.assertEqual(h.stage, 3)
        self.assertIn("-A UFW -j ACCEPT", h.filter)
        self.assertTrue(h.quarantined)

    def test_expired_activation_mid_transaction_restores(self):
        h = Host()
        h.expire_stage = 5
        self.assertEqual(h.run().status, "rolled_back_quarantined")
        self.assertEqual((h.filter, h.guards), (BASE, OLD))

    def test_lost_quarantine_requires_reproof_before_recovery(self):
        for possible in (True, False):
            h = Host()
            h.lose_quarantine_stage, h.recontain_ok = 2, possible
            expected = "rolled_back_quarantined" if possible else "containment_unverified"
            self.assertEqual(h.run().status, expected)
            self.assertIn("recontain", h.calls)
            if not possible:
                self.assertEqual(h.stage, 2)
                self.assertNotIn("restore_guards", h.calls)

    def test_restore_cannot_claim_success_after_late_filter_drift(self):
        h = Host()
        h.guard_ok = False
        restore = h.restore_guards
        def drift(*args):
            result = restore(*args)
            h.filter += "-A UFW -j ACCEPT\n"
            return result
        h.restore_guards = drift
        self.assertEqual(h.run().status, "rollback_unverified")
        self.assertTrue(h.quarantined)

    def test_invalid_approval_and_plan_drift_refuse_before_writes(self):
        for change in ("approval", "digest", "quarantine"):
            h = Host()
            if change == "approval":
                h.approval = ("0"*64, NOW + 60)
            elif change == "digest":
                h.sealed = "0"*64
            else:
                h.quarantined = False
            self.assertEqual(h.run().status, "refused")
            self.assertEqual(h.calls, [])

    def test_inverse_and_guard_restore_failures_are_not_success(self):
        h = Host()
        h.fail_stage, h.inverse_failure = 3, True
        self.assertEqual(h.run().status, "rollback_unverified")
        h = Host()
        h.guard_ok, h.restore_ok = False, False
        self.assertEqual(h.run().status, "rollback_unverified")


if __name__ == "__main__":
    unittest.main()
