"""Synthetic independently expected guard documents and read-only capture."""
import dataclasses
import json
import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_compatibility_nft as n
import ibkr_compatibility_plan as p
from test_ibkr_compatibility_plan import fixture


def doc(key, value="approved"):
    family, name = key
    return {"nftables": [{"table": {"family": family, "name": name}},
                         {"rule": {"family": family, "table": name, "chain": "c", "expr": [{"match": value}]}}]}


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.plan = p.prepare(**fixture())
        self.docs = {key: doc(key) for key in n.TABLES}
        self.calls = []
        def run(argv, **kwargs):
            self.calls.append(argv)
            keys = json.loads(kwargs["input"])["tables"]
            return SimpleNamespace(returncode=0, stdout=json.dumps([self.docs[tuple(k)] for k in keys]))
        self.proof = n.expected_proof(self.plan, run=run, readlink=lambda _: "net:[999]")

    def test_independent_proof_and_exact_recovery(self):
        self.assertFalse(n.LIVE_APPLY_ENABLED)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(x[:3] == ["unshare", "--net", "--"] for x in self.calls))
        self.assertEqual(n.expected_installed(self.plan, self.proof, self.docs), self.proof.combined)
        self.assertEqual(n.recovery_batches(self.plan, self.proof, self.docs), (
            ("namespace", "delete table inet olbos_ibkr_namespace\n"),
            ("host", "delete table inet olbos_ibkr_guard\ndelete table bridge olbos_ibkr_l2\n")))
        empty = dict.fromkeys(n.TABLES)
        n.initial_absent(self.plan, self.proof, empty)
        self.assertEqual(n.recovery_batches(self.plan, self.proof, empty), ())
        with self.assertRaises(ValueError):
            n.initial_absent(self.plan, self.proof, self.docs)

    def test_refuse_unknown_or_partial_guard_ownership(self):
        for changes in ({n.HOST[0]: None}, {n.NS[0]: doc(n.NS[0], "tampered")},
                        {n.HOST[1]: doc(n.NS[0])}):
            with self.assertRaises(ValueError):
                n.recovery_batches(self.plan, self.proof, self.docs | changes)
        with self.assertRaises(ValueError):
            n.recovery_batches(self.plan, self.proof, {})
        with self.assertRaises(ValueError):
            n.recovery_batches(dataclasses.replace(self.plan, host_nft="other"), self.proof, self.docs)

    def test_scratch_refuses_modified_plan_before_running(self):
        with self.assertRaises(ValueError):
            n.expected_proof(dataclasses.replace(self.plan, namespace_nft="table inet unexpected"),
                             run=lambda *a, **kw: self.fail("must not run"),
                             readlink=lambda _: "net:[999]")

    def test_capture_proves_absence_and_rejects_failed_reads(self):
        present = dict(self.docs)
        calls = []
        fail_table = False
        def read(argv, **kw):
            calls.append(argv)
            ns = argv[0] == "nsenter"
            cmd = argv[4:] if ns else argv
            keys = n.NS if ns else n.HOST
            if cmd == ["nft", "-j", "list", "tables"]:
                data = {"nftables": [{"table": {"family": f, "name": name}}
                                     for f, name in keys if (f, name) in present]}
            elif cmd[:4] == ["nft", "-j", "list", "table"]:
                if fail_table:
                    return SimpleNamespace(returncode=1, stdout="")
                data = present[tuple(cmd[4:])]
            else:
                self.fail(str(argv))
            return SimpleNamespace(returncode=0, stdout=json.dumps(data))
        readlink = lambda path: "net:[1234]" if "/4242/" in path else "net:[999]"
        self.assertEqual(n.capture(self.plan, read=read, readlink=readlink), present)
        del present[n.NS[0]]
        self.assertIsNone(n.capture(self.plan, read=read, readlink=readlink)[n.NS[0]])
        fail_table = True
        with self.assertRaises(ValueError):
            n.capture(self.plan, read=read, readlink=readlink)
        with self.assertRaises(ValueError):
            n.capture(self.plan, read=read, readlink=lambda _: "net:[999]")


if __name__ == "__main__":
    unittest.main()
