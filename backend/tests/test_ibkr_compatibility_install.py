"""The disabled host adapter against a synthetic host that models the nft tables and the filter ruleset."""
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import gateway_startup_gate as gate
import ibkr_bridge_layout as layout
import ibkr_compatibility_install as inst
import ibkr_compatibility_journal as journal
import ibkr_compatibility_nft as nft
import ibkr_compatibility_plan as p
import ibkr_compatibility_transaction as tx
import quarantine_apply as qa
from test_ibkr_compatibility_adapter import Host
from test_ibkr_compatibility_nft import doc

NOW = 1_800_000_000


def canonical_text(rules):
    return "-N " + layout.CHAIN + "\n" + "".join("-A " + layout.CHAIN + " " + " ".join(r) + "\n" for r in rules)


class SimHost(Host):
    def __init__(self):
        super().__init__()
        self.host_tables, self.ns_tables = {}, {}
        self.quarantine_tables = {key: doc(key) for key in qa.TABLES}
        self.fail = None          # a predicate(argv) -> rc 1 without effect
        self.writes = []

    def readlink(self, path):
        if "/4242/" in path:
            return "net:[1]"
        return "net:[999]" if "self" in path else "net:[2]"

    def command(self, argv):
        assert inst.allowed(argv, self.plan_for_allow), argv
        ns = argv[0] == "nsenter" and "nft" in argv
        cmd = argv[4:] if ns else argv
        ok = lambda out="": SimpleNamespace(returncode=0, stdout=out, stderr="")
        bad = SimpleNamespace(returncode=1, stdout="", stderr="Error: No such file or directory")
        if argv[0] == "unshare":
            return ok(json.dumps([self.quarantine_tables_template()[k] for k in qa.TABLES]))
        writing = (cmd[0] == "nft" and "-f" in cmd and "-c" not in cmd) or (cmd[0] == "iptables" and cmd[1] not in ("-S", "--version"))
        if writing:
            self.writes.append(argv)
        if self.fail and self.fail(argv):
            return bad
        tables = self.ns_tables if ns else self.host_tables
        if cmd[0] == "nft":
            rest = cmd[1:]
            if rest[0] == "-c":
                return ok()
            if rest[0] == "-f":
                text = pathlib.Path(rest[1]).read_text()
                if os.path.basename(rest[1]) == "quarantine.nft":
                    self.quarantine_tables = self.quarantine_tables_template()
                elif rest[1].endswith("undo-ns.nft") or rest[1].endswith("undo-host.nft"):
                    for line in text.splitlines():
                        _, _, fam, name = line.split()
                        del tables[(fam, name)]
                else:
                    for key in (nft.NS if ns else nft.HOST):
                        tables[key] = doc(key)
                return ok()
            if rest == ["-j", "list", "tables"]:
                return ok(json.dumps({"nftables": [{"table": {"family": f, "name": n}} for f, n in tables]}))
            if rest[:2] == ["list", "table"]:
                return ok("table x") if tuple(rest[2:]) in self.quarantine_tables else bad
            key = tuple(rest[3:])
            if key in qa.TABLES:
                return ok(json.dumps(self.quarantine_tables[key])) if key in self.quarantine_tables else bad
            return ok(json.dumps(tables[key])) if key in tables else bad
        if cmd[0] == "iptables" and writing:
            return ok() if self.apply_iptables(cmd[1:]) else bad
        return self.read(argv)

    def quarantine_tables_template(self):
        return {key: doc(key) for key in qa.TABLES}

    def apply_iptables(self, op):
        lines = self.filter.splitlines()
        if op[0] == "-N":
            lines.insert(lines.index("-N UFW") + 1, "-N " + op[1])
        elif op[0] == "-X":
            lines.remove("-N " + op[1])
        elif op[0] == "-A":
            last = max([i for i, x in enumerate(lines) if x.startswith("-A " + op[1] + " ")], default=lines.index("-N UFW") + 1)
            lines.insert(last + 1, "-A " + " ".join(op[1:]))
        elif op[0] == "-I":
            index = next(i for i, x in enumerate(lines) if x.startswith("-A DOCKER-USER "))
            lines.insert(index, "-A DOCKER-USER " + " ".join(op[3:]))
        elif op[0] == "-D":
            lines.remove("-A " + " ".join(op[1:]))
        self.filter = "\n".join(lines) + "\n"
        return True

    def scratch(self, argv, **kwargs):
        payload = json.loads(kwargs["input"])
        if isinstance(payload, list):
            return SimpleNamespace(returncode=0, stdout=canonical_text(payload))
        return SimpleNamespace(returncode=0, stdout=json.dumps([doc(tuple(k)) for k in payload["tables"]]))


class InstallFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.run_dir, self.journal_dir = str(root / "run"), str(root / "journal")
        self.patch(inst, "RUN_DIR", self.run_dir)
        self.patch(gate, "_trusted_file", lambda path, uid, lstat: True)
        self.activation = None
        self.patch(inst.gs, "_activation", lambda *a: self.activation or (None, None))
        self.host = SimHost()
        self.host.plan_for_allow = None

    def patch(self, obj, name, value):
        patcher = mock.patch.object(obj, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, **kw):
        defaults = dict(records=self.host.inputs["records"], expected=self.host.inputs["expected"], ids=self.host.ids,
                        clock=lambda: NOW, owner_uid=os.geteuid(), readlink=self.host.readlink,
                        run_dir=self.run_dir, journal_dir=self.journal_dir, scratch_run=self.host.scratch,
                        review_dir=str(pathlib.Path(self.tmp.name) / "review"))
        return inst.install(self.host.command, **(defaults | kw))

    def approve(self):
        """Do the dry run, then bind an activation to its digest, as the owner would."""
        out = self.call()
        sealed = next(x for x in out.lines if x.startswith("sealed")).split()[-1]
        guards = next(x for x in out.lines if x.startswith("expected")).split()
        fps = tuple(x.split("=")[1] for x in guards[-2:])
        self.activation = (tx.activation_digest(sealed, fps, NOW + 600), NOW + 600)
        identity = json.loads(self.plan().identity_json)
        self.assertTrue(identity)
        self.host.plan_for_allow = self.plan()
        return sealed

    def plan(self):
        return self.host.plan()

    def apply(self, **kw):
        sealed = self.approve()
        return self.call(execute=True, confirm=sealed[:12], enabled=True, **kw)

    def test_no_test_writes_to_the_real_state_directories(self):
        """A draft left in the real review directory would block a real one (it is never overwritten)."""
        with mock.patch.object(inst, "review_draft", return_value="0" * 64) as draft:
            self.assertEqual(self.apply().status, "verified_quarantined")
        self.assertTrue(draft.call_args.args[5].startswith(self.tmp.name), draft.call_args.args[5])

    def assert_untouched(self):
        self.assertEqual(self.host.writes, [])
        self.assertEqual(self.host.filter, Host().filter)
        self.assertEqual((self.host.host_tables, self.host.ns_tables), ({}, {}))

class InstallTests(InstallFixture):
    def test_disabled_and_dry_run_change_nothing(self):
        self.assertTrue(inst.LIVE_APPLY_ENABLED)
        sealed = self.approve()
        out = self.call(execute=True, confirm=sealed[:12], enabled=False)
        self.assertEqual(out.status, "refused")
        self.assertIn("LIVE_APPLY_ENABLED", " ".join(out.lines))
        self.assert_untouched()
        self.assertFalse(os.path.exists(self.journal_dir))

    def test_install_succeeds_keeps_quarantine_and_journals_every_step(self):
        out = self.apply()
        self.assertEqual(out.status, "verified_quarantined", out.lines)
        self.assertIn(layout.HOOK, self.host.filter)
        self.assertEqual(set(self.host.host_tables), set(nft.HOST))
        self.assertEqual(set(self.host.ns_tables), set(nft.NS))
        self.assertEqual(set(self.host.quarantine_tables), set(qa.TABLES))
        records = [json.loads(p.read_bytes()) for p in sorted(pathlib.Path(self.journal_dir).iterdir())]
        self.assertEqual([(r["kind"], r["phase"]) for r in records],
                         [("begin", 0)] + [(k, n) for n in range(1, 8) for k in ("intent", "observed")])
        for path in pathlib.Path(self.journal_dir).iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)

    def test_every_failed_mutation_rolls_back_to_the_exact_baseline(self):
        for index in range(7):
            with self.subTest(mutation=index):
                self.setUp()
                seen = []

                def fail(argv):
                    cmd = argv[4:] if argv[0] == "nsenter" else argv
                    writing = (cmd[0] == "nft" and cmd[1] == "-f") or (cmd[0] == "iptables" and cmd[1] not in ("-S", "--version"))
                    if not writing:
                        return False
                    seen.append(argv)
                    return len(seen) == index + 1
                self.host.fail = fail
                out = self.apply()
                self.assertEqual(out.status, "rolled_back_quarantined", out.lines)
                self.assertEqual(self.host.filter, Host().filter)
                self.assertEqual((self.host.host_tables, self.host.ns_tables), ({}, {}))
                self.assertEqual(set(self.host.quarantine_tables), set(qa.TABLES))

    def test_refusals_before_any_write(self):
        cases = {
            "quarantine": lambda: self.host.quarantine_tables.clear(),
            "writes": lambda: self.host.containers[self.host.ids["backend_id"]]["Config"]["Env"].append("BROKER_WRITES_ENABLED=true"),
            "gateway": lambda: self.host.containers[self.host.ids["gateway_id"]]["State"].update(Status="exited"),
        }
        for name, break_it in cases.items():
            with self.subTest(name):
                self.setUp()
                sealed = self.approve()
                break_it()
                out = self.call(execute=True, confirm=sealed[:12], enabled=True)
                self.assertEqual(out.status, "refused", out.lines)
                self.assertEqual(self.host.writes, [])

    def test_wrong_confirm_missing_activation_and_existing_tables_refuse(self):
        sealed = self.approve()
        self.assertEqual(self.call(execute=True, confirm="0" * 12, enabled=True).status, "refused")
        self.activation = None
        self.assertEqual(self.call(execute=True, confirm=sealed[:12], enabled=True).status, "refused")
        self.assert_untouched()
        self.setUp()
        self.host.host_tables[nft.HOST[0]] = doc(nft.HOST[0])
        self.assertEqual(self.apply().status, "refused")
        self.assertEqual(self.host.writes, [])

    def test_matching_tables_of_unknown_origin_are_not_adopted(self):
        self.host.host_tables.update({key: doc(key) for key in nft.HOST})
        self.host.ns_tables.update({key: doc(key) for key in nft.NS})
        out = self.apply()
        self.assertEqual(out.status, "refused", out.lines)
        self.assertEqual(self.host.writes, [])
        self.assertEqual(set(self.host.host_tables), set(nft.HOST))

    def test_a_leftover_journal_blocks_a_new_attempt(self):
        os.makedirs(self.journal_dir, mode=0o700)
        pathlib.Path(self.journal_dir, "record-000.json").write_text("{}")
        out = self.apply()
        self.assertEqual(out.status, "refused")
        self.assertEqual(self.host.writes, [])

    def test_drift_after_the_first_write_stops_the_forward_path(self):
        backend = lambda: self.host.containers[self.host.ids["backend_id"]]
        cases = {
            "endpoint": lambda: backend()["State"].update(StartedAt="2026-12-21T02:00:00Z"),
            "marker": lambda: self.patch(gate, "_trusted_file", lambda *a: False),
            "activation": lambda: setattr(self, "activation", None),
        }
        for name, drift in cases.items():
            with self.subTest(name):
                self.setUp()

                def fail(argv, drift=drift):
                    if len(self.host.writes) == 3 and argv == self.host.writes[-1]:
                        drift()
                    return False
                self.host.fail = fail
                out = self.apply()
                self.assertEqual(out.status, "rolled_back_quarantined", out.lines)
                self.assertEqual(self.host.filter, Host().filter)
                self.assertEqual((self.host.host_tables, self.host.ns_tables), ({}, {}))
                self.assertEqual(len([w for w in self.host.writes if "-I" in w]), 0)

    def test_unrelated_filter_drift_is_never_overwritten(self):
        def fail(argv):
            if len(self.host.writes) == 4 and argv == self.host.writes[-1]:
                self.host.filter += "-A UFW -j ACCEPT\n"
            return False
        self.host.fail = fail
        out = self.apply()
        self.assertEqual(out.status, "rollback_unverified", out.lines)
        self.assertIn("-A UFW -j ACCEPT", self.host.filter)
        self.assertEqual(set(self.host.quarantine_tables), set(qa.TABLES))

    def test_command_templates_refuse_everything_else(self):
        plan = self.plan()
        for argv in (["iptables", "-F"], ["iptables", "-P", "FORWARD", "ACCEPT"], ["nft", "flush", "ruleset"],
                     ["nft", "-f", "/etc/passwd"], ["nft", "delete", "table", "inet", "olbos_ibkr_quarantine"],
                     ["nsenter", "-t", "1", "-n", "nft", "-j", "list", "tables"], gate.DOCKER + ["start", "a" * 64]):
            self.assertFalse(inst.allowed(argv, plan), argv)
        self.assertFalse(inst.allowed(["iptables", "-N", plan.owned_chain]))


if __name__ == "__main__":
    unittest.main()
