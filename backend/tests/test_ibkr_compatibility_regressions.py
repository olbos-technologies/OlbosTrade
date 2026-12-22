"""Regression tests for safety rules in the compatibility stack (#384 to #389) that deliberate breakage showed were not pinned.

Each case fails when the rule it names is removed from the module. They drive the same fake host, guard documents and journal helpers the
stack's own tests use; no kernel, Docker or live operation.
"""
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_bridge_layout as layout
import ibkr_compatibility_journal as j
import ibkr_compatibility_nft as n
import ibkr_compatibility_transaction as tx
import test_ibkr_compatibility_journal as journal_tests
import test_ibkr_compatibility_nft as nft_tests
from test_ibkr_compatibility_transaction import Host, NOW, WANT, OLD


def forward_ops(host):
    return [c for c in host.calls if isinstance(c, tuple) and c[0] in ("-N", "-A", "-I")]


def inverse_ops(host):
    return [c for c in host.calls if isinstance(c, tuple) and c[0] in ("-D", "-X")]


class TransactionRegressions(unittest.TestCase):
    def test_a_different_but_valid_approval_appearing_mid_transaction_stops_it(self):
        """The approval is pinned at the first precondition; a replacement, even a valid one, is not accepted later."""
        class Swapping(Host):
            def activation(self):
                if self.stage >= 1:
                    return (tx.activation_digest(self.sealed, WANT, NOW + 120), NOW + 120)
                return self.approval
        h = Swapping()
        self.assertEqual(h.run().status, "rolled_back_quarantined")
        self.assertEqual(len(forward_ops(h)), 1)                          # no second forward operation after the swap
        self.assertEqual((h.filter, h.guards), (h.filter, OLD))
        self.assertTrue(h.quarantined)

    def test_guard_drift_between_filter_operations_stops_before_the_next_one(self):
        class Drifting(Host):
            def filter_op(self, argv):
                result = super().filter_op(argv)
                if self.stage == 1:
                    self.guards = ("e" * 64, WANT[1])                       # a guard table changed after the first filter increment
                return result
        h = Drifting()
        self.assertIn(h.run().status, ("rolled_back_quarantined", "rollback_unverified"))
        self.assertEqual(len(forward_ops(h)), 1)                          # nothing further was added on top of drifted guards
        self.assertTrue(h.quarantined)

    def test_an_unexpected_owned_stage_after_a_failed_operation_is_never_reversed(self):
        """If the live owned stage is neither the last verified stage nor the attempted one, recovery must not guess."""
        class Concurrent(Host):
            def filter_op(self, argv):
                pairs = tx._operations(self.plan)
                if self.stage == 1 and argv == pairs[1][0]:
                    self.calls.append(argv)
                    self.stage = 4                                          # someone else advanced the owned chain while this op "failed"
                    self._snapshot()
                    return False
                return super().filter_op(argv)
        h = Concurrent()
        self.assertEqual(h.run().status, "rollback_unverified")
        self.assertEqual(inverse_ops(h), [])                              # nothing was deleted
        self.assertEqual(h.stage, 4)
        self.assertTrue(h.quarantined)


class JournalFileRegressions(unittest.TestCase):
    def setUp(self):
        base = journal_tests.JournalTests()
        base.setUp()
        self.bound = base.bound
        self.dir = tempfile.mkdtemp(prefix="journal-regress-")
        os.chmod(self.dir, 0o700)
        self.fd = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        j.append(self.fd, self.bound, "0" * 64, "begin", 0)
        self.record = os.path.join(self.dir, "record-000.json")

    def tearDown(self):
        os.close(self.fd)

    def test_the_control_reads_back(self):
        self.assertEqual(len(j.read_records(self.fd, self.bound)), 1)

    def test_a_record_that_is_not_read_only_is_refused(self):
        os.chmod(self.record, 0o600)
        with self.assertRaises(ValueError):
            j.read_records(self.fd, self.bound)

    def test_a_hard_linked_record_is_refused(self):
        other = tempfile.mkdtemp(prefix="journal-regress-other-")
        os.link(self.record, os.path.join(other, "alias"))               # a second name outside the journal directory
        self.assertEqual(os.stat(self.record).st_nlink, 2)
        with self.assertRaises(ValueError):
            j.read_records(self.fd, self.bound)

    def test_a_record_with_group_or_other_bits_is_refused(self):
        os.chmod(self.record, 0o440)
        with self.assertRaises(ValueError):
            j.read_records(self.fd, self.bound)


class GuardCaptureRegressions(unittest.TestCase):
    def setUp(self):
        base = nft_tests.GuardTests()
        base.setUp()
        self.plan, self.docs = base.plan, base.docs

    def reader(self, flip):
        state = {"calls": 0}

        def read(argv, **kw):
            ns = argv[0] == "nsenter"
            cmd = argv[4:] if ns else argv
            keys = n.NS if ns else n.HOST
            if cmd == ["nft", "-j", "list", "tables"]:
                state["calls"] += 1
                present = [k for k in keys if not (flip == "membership" and ns is False and k == n.HOST[1] and state["calls"] % 2 == 0)]
                return SimpleNamespace(returncode=0, stdout=json.dumps({"nftables": [{"table": {"family": f, "name": name}} for f, name in present]}))
            if cmd[:4] == ["nft", "-j", "list", "table"]:
                doc = self.docs[tuple(cmd[4:])]
                if flip == "fingerprint" and tuple(cmd[4:]) == n.HOST[0]:
                    state["calls"] += 1
                    if state["calls"] > 4:
                        doc = nft_tests.doc(n.HOST[0], "changed-after-first-read")
                return SimpleNamespace(returncode=0, stdout=json.dumps(doc))
            raise AssertionError(argv)
        return read

    def readlink(self, path):
        return "net:[1234]" if "/4242/" in path else "net:[999]"

    def test_the_control_captures(self):
        self.assertEqual(n.capture(self.plan, read=self.reader(None), readlink=self.readlink), self.docs)

    def test_table_membership_that_changes_between_the_list_and_the_reads_is_refused(self):
        with self.assertRaises(ValueError):
            n.capture(self.plan, read=self.reader("membership"), readlink=self.readlink)

    def test_a_table_whose_fingerprint_changes_between_two_captures_is_refused(self):
        with self.assertRaises(ValueError):
            n.capture(self.plan, read=self.reader("fingerprint"), readlink=self.readlink)


if __name__ == "__main__":
    unittest.main()
