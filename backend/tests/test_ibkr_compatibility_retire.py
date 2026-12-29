"""Removing an installed firewall whose containers were replaced: exact ownership, containment first, resumable, nothing else touched."""
import json
import os
import pathlib
import unittest
from types import SimpleNamespace

import test_ibkr_compatibility_install as base
import ibkr_bridge_layout as layout
import ibkr_compatibility_install as inst
import ibkr_compatibility_receipt as receipt
import ibkr_compatibility_retire as ret
import quarantine_apply as qa
from test_ibkr_compatibility_adapter import Host


class RetireTests(base.InstallFixture):
    def setUp(self):
        super().setUp()
        self.review_dir = str(pathlib.Path(self.tmp.name) / "review")
        self.assertEqual(self.apply(review_dir=self.review_dir).status, "verified_quarantined")
        self.gateway, self.holder = "exited", "running"
        self.removals, self.cut = [], None
        new = "-A DOCKER-FORWARD -i br-dashboard -j ACCEPT"      # another application was deployed since
        self.host.filter += new + "\n"
        self.expected_filter = Host().filter + new + "\n"

    def command(self, argv):
        assert ret.allowed(argv), argv
        ok = lambda text: SimpleNamespace(returncode=0, stdout=text, stderr="")
        if argv == ret._state_argv(ret.gate.GATEWAY_NAME):
            return ok(f"{'7' * 64} {self.gateway}\n" if self.gateway else "")
        if argv == ret._state_argv(ret.gate.HOLDER_NAME):
            return ok(f"{self.host.ids['holder_id']} {self.holder}\n")
        if argv[-2:-1] == ["{{.State.Pid}}"]:
            return ok("4242\n")
        writing = argv in (ret.HOOK, ret.FLUSH, ret.DROP_CHAIN) or "undo-" in argv[-1]
        if writing:
            if self.cut is not None and len(self.removals) == self.cut:
                raise KeyboardInterrupt
            self.removals.append(argv)
        if argv == ret.FLUSH:
            self.host.filter = "".join(x + "\n" for x in self.host.filter.splitlines() if not x.startswith(f"-A {layout.CHAIN} "))
            return ok("")
        if writing and argv[0] == "iptables":
            self.host.apply_iptables(argv[1:])
            return ok("")
        return self.host.command(argv)

    def retire(self, **kw):
        return ret.retire(self.command, **(dict(owner_uid=os.geteuid(), run_dir=self.run_dir, journal_dir=self.journal_dir,
                                                review_dir=self.review_dir) | kw))

    def digest(self):
        out = self.retire()
        self.assertEqual(out.status, "dry_run", out.lines)
        return out.lines[1].split()[-1][:12]

    def test_no_test_writes_to_the_real_state_directories(self):
        """The shared fixture's check, for a host that already has an installation: every record lives in the temporary directory."""
        self.assertTrue(os.path.exists(os.path.join(self.review_dir, receipt.DRAFT_NAME)))
        for path in (self.review_dir, self.run_dir, self.journal_dir, inst.bundle_path(self.journal_dir)):
            self.assertTrue(path.startswith(self.tmp.name) and os.path.exists(path), path)

    def test_it_removes_only_the_installation_and_keeps_the_quarantine_other_rules_and_records(self):
        confirm = self.digest()
        self.assertEqual(self.removals, [])
        out = self.retire(execute=True, confirm=confirm)
        self.assertEqual(out.status, "retired_quarantined", out.lines)
        self.assertEqual(self.host.filter, self.expected_filter)
        self.assertEqual((self.host.host_tables, self.host.ns_tables), ({}, {}))
        self.assertEqual(set(self.host.quarantine_tables), set(qa.TABLES))
        left = sorted(p.name for p in pathlib.Path(self.tmp.name).iterdir() if "journal" in p.name)
        self.assertTrue(len(left) == 2 and all(".retired-" in name for name in left), left)
        self.assertFalse(os.path.exists(os.path.join(self.review_dir, receipt.DRAFT_NAME)))
        self.assertEqual(self.retire().status, "refused")        # nothing recorded any more

    def test_records_of_an_earlier_retirement_in_the_same_state_are_kept_and_do_not_stop_it(self):
        """2026-12-29: the second replacement met the first one's directory and stopped after the firewall was already gone."""
        confirm = self.digest()
        earlier = pathlib.Path(self.journal_dir.rstrip("/") + f".retired-{confirm}")
        earlier.mkdir()
        (earlier / "record").write_text("earlier")
        out = self.retire(execute=True, confirm=confirm)
        self.assertEqual(out.status, "retired_quarantined", out.lines)
        self.assertEqual((earlier / "record").read_text(), "earlier")
        self.assertTrue(os.path.isdir(self.journal_dir.rstrip("/") + f".retired-{confirm}.1"))
        self.assertFalse(os.path.lexists(self.journal_dir.rstrip("/")) or os.path.lexists(inst.bundle_path(self.journal_dir)))

    def test_it_works_when_the_recorded_backend_and_gateway_are_gone(self):
        for ident in ("backend_id", "gateway_id"):
            del self.host.containers[self.host.ids[ident]]
        self.gateway = None
        self.assertEqual(self.retire(execute=True, confirm=self.digest()).status, "retired_quarantined")

    def test_an_interruption_after_any_step_can_be_repeated(self):
        for cut in range(5):
            with self.subTest(cut=cut):
                self.setUp()
                confirm, self.cut = self.digest(), cut
                with self.assertRaises(KeyboardInterrupt):
                    self.retire(execute=True, confirm=confirm)
                self.assertEqual(set(self.host.quarantine_tables), set(qa.TABLES))
                self.cut = None
                self.assertEqual(self.retire(execute=True, confirm=self.digest()).status, "retired_quarantined")
                self.assertEqual(self.host.filter, self.expected_filter)

    def test_it_refuses_without_containment_or_with_anything_unknown_and_changes_nothing(self):
        chain = f"-A {layout.CHAIN} -j ACCEPT\n"
        cases = {
            "no quarantine": lambda: self.host.quarantine_tables.clear(),
            "gateway running": lambda: setattr(self, "gateway", "running"),
            "gateway paused": lambda: setattr(self, "gateway", "paused"),
            "holder stopped": lambda: setattr(self, "holder", "exited"),
            "extra owned rule": lambda: setattr(self.host, "filter", self.host.filter + chain),
            "foreign jump": lambda: setattr(self.host, "filter", self.host.filter + f"-A UFW -j {layout.CHAIN}\n"),
            "second hook": lambda: setattr(self.host, "filter", self.host.filter + layout.HOOK + "\n"),
            "hook not first": lambda: setattr(self.host, "filter", self.host.filter.replace(layout.HOOK, "-A DOCKER-USER -j RETURN\n" + layout.HOOK)),
            "one host table missing": lambda: self.host.host_tables.pop(next(iter(self.host.host_tables))),
            "changed table": lambda: self.host.host_tables.update({k: {"nftables": [*json.loads(json.dumps(v))["nftables"], {"chain": {
                "family": k[0], "table": k[1], "name": "extra"}}]} for k, v in list(self.host.host_tables.items())[:1]}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                confirm = self.digest()
                change()
                before = (self.host.filter, dict(self.host.host_tables), dict(self.host.ns_tables))
                self.assertEqual(self.retire(execute=True, confirm=confirm).status, "refused", name)
                self.assertEqual((self.removals, before), ([], (self.host.filter, self.host.host_tables, self.host.ns_tables)))

    def test_a_wrong_confirmation_or_a_changed_state_removes_nothing(self):
        confirm = self.digest()
        self.assertEqual(self.retire(execute=True, confirm="0" * 12).status, "refused")
        self.host.filter += "-A DOCKER-FORWARD -i br-other -j ACCEPT\n"
        self.assertEqual(self.retire(execute=True, confirm=confirm).status, "refused")
        self.assertEqual(self.removals, [])

    def test_the_quarantine_disappearing_midway_stops_the_removal(self):
        confirm, real = self.digest(), self.command

        def command(argv):
            result = real(argv)
            if argv == ret.HOOK:
                self.host.quarantine_tables.clear()
            return result
        out = ret.retire(command, execute=True, confirm=confirm, owner_uid=os.geteuid(), run_dir=self.run_dir, journal_dir=self.journal_dir,
                         review_dir=self.review_dir)
        self.assertEqual((out.status, self.removals), ("retire_unverified", [ret.HOOK]))

    def test_the_command_list_holds_no_other_write(self):
        for argv in (["iptables", "-F"], ["iptables", "-F", "DOCKER-USER"], ["iptables", "-X"], ["nft", "flush", "ruleset"],
                     ["nft", "delete", "table", "inet", "olbos_ibkr_quarantine"], ["docker", "rm", "x"], ret.gate.DOCKER + ["start", "7" * 64],
                     ["iptables", "-I", "DOCKER-USER", "1", "-j", "ACCEPT"]):
            self.assertFalse(ret.allowed(argv), argv)
        self.assertNotIn("quarantine", "".join(ret.UNDO.values()))
