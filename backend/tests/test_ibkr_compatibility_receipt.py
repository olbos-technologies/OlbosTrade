"""Receipt candidate tests use only synthetic observations and temporary files."""
import copy
import dataclasses
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_compatibility_receipt as r
import ibkr_compatibility_nft as n
import ibkr_compatibility_transaction as tx
import ibkr_bridge_layout as layout
from test_ibkr_compatibility_adapter import Host
from test_ibkr_compatibility_nft import doc
from test_ibkr_compatibility_plan import BASE

NOW = 1800000000


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.plan = Host().plan()
        self.canonical = "-N "+layout.CHAIN+"\n"+"".join(
            "-A "+layout.CHAIN+" "+" ".join(rule)+"\n" for rule in self.plan.owned_rules)
        self.docs = {key: doc(key) for key in n.TABLES}
        self.proof = n.GuardProof(self.plan.digest, n.snapshot_fingerprints(self.docs),
                                  (n._combined([self.docs[k] for k in n.HOST]),
                                   n._combined([self.docs[k] for k in n.NS])))
        sealed = tx.sealed_digest(self.plan, self.canonical)
        activation = (tx.activation_digest(sealed, self.proof.combined, NOW+60), NOW+60)
        lines = BASE.splitlines()
        lines.insert(lines.index("-N UFW")+1, "-N "+layout.CHAIN)
        lines.insert(lines.index("-A DOCKER-USER -i unrelated -j RETURN"), layout.HOOK)
        lines.extend(self.canonical.splitlines()[1:])
        self.obs = r.Observation(json.loads(self.plan.identity_json)["endpoint_snapshot"],
                                 "\n".join(lines)+"\n", self.docs, True, True, activation)
        self.result = tx.Result("verified_quarantined", "test", sealed, activation, self.proof.combined)

    def build(self, observe=None, **kw):
        return r.build_draft(self.plan, self.canonical, self.proof,
                             kw.get("result", self.result), observe or (lambda: self.obs),
                             clock=kw.get("clock", lambda: NOW))

    def test_receipt_matches_existing_gate_inputs(self):
        self.assertFalse(r.PUBLICATION_ENABLED)
        draft = self.build()
        data = json.loads(draft.contents)
        self.assertEqual(data["status"], "review_only_not_approval")
        self.assertEqual(data["plan_digest"], self.plan.digest)
        fields = data["fields"]
        self.assertEqual(fields["filter_baseline"], BASE)
        self.assertEqual(fields["filter_owned"], self.canonical)
        expected = dict(self.obs.endpoint, host=self.proof.combined[0],
                        namespace=self.proof.combined[1],
                        filter_layout=layout.verify_installed(BASE, self.obs.filter_text, self.canonical))
        self.assertEqual(json.loads(fields["endpoint_binding"]), expected)
        self.assertEqual(fields["policy_fingerprints"], "host="+expected["host"]+"\nnamespace="+expected["namespace"]+"\n")
        self.assertEqual(draft.digest, self.build().digest)

    def test_refuse_every_unverified_state(self):
        endpoint = copy.deepcopy(self.obs.endpoint)
        endpoint["processes"][0]["pid"] += 1
        for kwargs in (dict(endpoint=endpoint), dict(quarantine_verified=False),
                       dict(marker_verified=False), dict(filter_text=BASE),
                       dict(guard_docs=self.docs | {n.NS[0]: None}),
                       dict(activation=("f"*64, NOW+60))):
            with self.subTest(kwargs=list(kwargs)), self.assertRaises(ValueError):
                self.build(lambda: dataclasses.replace(self.obs, **kwargs))
        with self.assertRaises(ValueError):
            self.build(result=tx.Result("rolled_back_quarantined", "test"))
        with self.assertRaises(ValueError):
            self.build(clock=lambda: NOW+60)
        for result in (dataclasses.replace(self.result, sealed="f"*64),
                       dataclasses.replace(self.result, guard_fingerprints=("e"*64, "f"*64)),
                       dataclasses.replace(self.result, activation=("a"*64, NOW+60))):
            with self.assertRaises(ValueError):
                self.build(result=result)

    def test_second_read_is_required_and_must_match(self):
        observations = iter([self.obs, dataclasses.replace(self.obs, marker_verified=False)])
        with self.assertRaises(ValueError):
            self.build(lambda: next(observations))
        sealed = tx.sealed_digest(self.plan, self.canonical)
        fresh = (tx.activation_digest(sealed, self.proof.combined, NOW+61), NOW+61)
        observations = iter([self.obs, dataclasses.replace(self.obs, activation=fresh)])
        with self.assertRaises(ValueError):
            self.build(lambda: next(observations))

    def test_atomic_no_clobber_private_draft(self):
        draft = self.build()
        with tempfile.TemporaryDirectory() as path:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                dest = pathlib.Path(path)/r.DRAFT_NAME
                self.assertEqual(r.write_draft(fd, draft), draft.digest)
                self.assertEqual(dest.read_bytes(), draft.contents)
                self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o400)
                with self.assertRaises(FileExistsError):
                    r.write_draft(fd, draft)
                self.assertEqual(list(pathlib.Path(path).iterdir()), [dest])
                dest.unlink()
                dest.symlink_to("/dev/null")
                with self.assertRaises(FileExistsError):
                    r.write_draft(fd, draft)
                self.assertTrue(dest.is_symlink())
                self.assertEqual(list(pathlib.Path(path).iterdir()), [dest])
                os.chmod(path, 0o755)
                with self.assertRaises(ValueError):
                    r.write_draft(fd, draft)
            finally:
                os.close(fd)


if __name__ == "__main__":
    unittest.main()
