"""Synthetic crash boundaries and durable journal file tests, no live writes."""
import copy
import dataclasses
import json
import os
import pathlib
import tempfile
import unittest

import test_ibkr_compatibility_receipt as receipt_tests
import ibkr_compatibility_journal as j
import ibkr_compatibility_nft as nft
import ibkr_bridge_layout as layout
from test_ibkr_compatibility_plan import BASE


class JournalTests(unittest.TestCase):
    def setUp(self):
        data = receipt_tests.ReceiptTests()
        data.setUp()
        self.plan, self.canonical, self.proof = data.plan, data.canonical, data.proof
        self.docs, self.endpoint, self.activation = data.docs, data.obs.endpoint, data.obs.activation
        self.bound = j.binding(self.plan, self.canonical, self.proof, self.activation)
        self.records = []
        self.add("begin", 0)

    def add(self, kind, phase):
        self.records.append(j.record(self.records, self.bound, kind, phase))

    def evidence(self, phase):
        docs = dict.fromkeys(nft.TABLES)
        if phase >= 1:
            docs.update({key: self.docs[key] for key in nft.HOST})
        if phase >= 2:
            docs.update({key: self.docs[key] for key in nft.NS})
        step = max(0, phase-2)
        lines = BASE.splitlines()
        if step:
            lines.insert(lines.index("-N UFW")+1, "-N "+layout.CHAIN)
            lines.extend(self.canonical.splitlines()[1:min(step, 4)])
        if step == 5:
            lines.insert(lines.index("-A DOCKER-USER -i unrelated -j RETURN"), layout.HOOK)
        return j.LiveEvidence(self.endpoint, "\n".join(lines)+"\n", docs, True, True)

    def classify(self, *phases):
        observations = iter([self.evidence(p) for p in phases])
        return j.classify(self.records, self.plan, self.canonical, self.proof,
                          self.activation, lambda: next(observations))

    def test_every_forward_and_reverse_crash_boundary(self):
        self.assertFalse(j.LIVE_RECOVERY_ENABLED)
        for target in range(1, 8):
            self.add("intent", target)
            self.assertEqual(self.classify(target-1, target-1), target-1)
            self.assertEqual(self.classify(target, target), target)
            with self.assertRaises(ValueError):
                self.classify(target-1, target)
            self.add("observed", target)
        for target in range(6, -1, -1):
            self.add("intent", target)
            self.assertEqual(self.classify(target+1, target+1), target+1)
            self.assertEqual(self.classify(target, target), target)
            self.add("observed", target)
        self.assertEqual(j.replay(self.records, self.bound).phase, 0)
        with self.assertRaises(ValueError):
            self.add("intent", 1)

    def test_unrecorded_change_and_failed_forward(self):
        with self.assertRaises(ValueError):
            self.classify(1, 1)
        self.add("intent", 1)
        with self.assertRaises(ValueError):
            self.classify(2, 2)
        self.add("observed", 0)
        with self.assertRaises(ValueError):
            self.add("intent", 1)

    def test_recovery_event_latches_rollback_only(self):
        self.add("intent", 1)
        self.assertEqual(self.classify(1, 1), 1)
        self.add("recover", 1)
        with self.assertRaises(ValueError):
            self.add("intent", 2)
        self.add("intent", 0)
        self.add("observed", 0)
        self.assertTrue(j.replay(self.records, self.bound).rollback_only)
        self.assertEqual(self.classify(0, 0), 0)

    def test_tampering_or_containment_loss_refuses(self):
        self.add("intent", 1)
        self.add("observed", 1)
        altered = json.loads(self.records[1])
        altered["phase"] = 2
        with self.assertRaises(ValueError):
            j.replay([self.records[0], j.canonical(altered), self.records[2]], self.bound)
        with self.assertRaises(ValueError):
            j.replay(self.records, "a"*64)
        with self.assertRaises(ValueError):
            j.replay(self.records[1:], self.bound)
        ev = self.evidence(1)
        changed = copy.deepcopy(ev.endpoint)
        changed["gateway_id"] = "f"*64
        for changes in (dict(endpoint=changed), dict(quarantine_verified=False),
                        dict(marker_verified=False), dict(guards=ev.guards | {nft.HOST[0]: None}),
                        dict(filter_text=ev.filter_text+"-A UFW -j ACCEPT\n")):
            with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                j.classify(self.records, self.plan, self.canonical, self.proof,
                           self.activation, lambda: dataclasses.replace(ev, **changes))

    def test_durable_no_clobber_and_orphan_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                head = j.append(fd, self.bound, "0"*64, "begin", 0)
                with self.assertRaises(ValueError):
                    j.append(fd, self.bound, "0"*64, "begin", 0)
                head = j.append(fd, self.bound, head, "intent", 1)
                self.assertEqual(j.replay(j.read_records(fd, self.bound), self.bound).pending, 1)
                orphan = pathlib.Path(tmp)/".pending-interrupted"
                orphan.touch()
                with self.assertRaises(ValueError):
                    j.read_records(fd, self.bound)
                orphan.unlink()
                dest = pathlib.Path(tmp)/"record-001.json"
                dest.unlink()
                dest.symlink_to("/dev/null")
                with self.assertRaises(OSError):
                    j.read_records(fd, self.bound)
            finally:
                os.close(fd)


if __name__ == "__main__":
    unittest.main()
