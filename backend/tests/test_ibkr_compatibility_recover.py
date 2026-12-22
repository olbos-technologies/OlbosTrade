"""Crash recovery against the synthetic host: every interrupted boundary, refusals and resumption."""
import os
import pathlib
import unittest

import test_ibkr_compatibility_install as base
import gateway_startup_gate as gate
import ibkr_bridge_layout as layout
import ibkr_compatibility_install as inst
import ibkr_compatibility_journal as journal
import ibkr_compatibility_nft as nft
import ibkr_compatibility_recover as rec
import quarantine_apply as qa
from test_ibkr_compatibility_adapter import Host


class Crash(BaseException):
    """Stands in for the process dying: nothing in the tool may catch it."""


def is_write(argv):
    cmd = argv[4:] if argv[0] == "nsenter" else argv
    return (cmd[0] == "nft" and cmd[1] == "-f") or (cmd[0] == "iptables" and cmd[1] not in ("-S", "--version"))


class RecoverTests(base.InstallFixture):
    def crash_install(self, at, after_effect):
        """Die at the ``at``-th live write, before it takes effect or just after."""
        seen = []
        real = self.host.command

        def command(argv):
            if is_write(argv):
                seen.append(argv)
                if len(seen) == at:
                    if after_effect:
                        real(argv)
                    raise Crash()
            return real(argv)
        self.host.command = command
        with self.assertRaises(Crash):
            self.apply()
        self.host.command = real

    def recover(self, **kw):
        defaults = dict(owner_uid=os.geteuid(), readlink=self.host.readlink, run_dir=self.run_dir,
                        journal_dir=self.journal_dir)
        return rec.recover(self.host.command, **(defaults | kw))

    def confirm(self):
        out = self.recover()
        self.assertEqual(out.status, "dry_run", out.lines)
        return out.lines[0].split()[-1][:12]

    def assert_clean(self):
        self.assertEqual(self.host.filter, Host().filter)
        self.assertEqual((self.host.host_tables, self.host.ns_tables), ({}, {}))
        self.assertEqual(set(self.host.quarantine_tables), set(qa.TABLES))

    def test_disabled_by_default(self):
        self.assertFalse(journal.LIVE_RECOVERY_ENABLED)
        self.crash_install(4, True)
        writes = len(self.host.writes)
        out = self.recover(execute=True, confirm=self.confirm())
        self.assertEqual(out.status, "refused")
        self.assertIn("LIVE_RECOVERY_ENABLED", " ".join(out.lines))
        self.assertEqual(self.recover(execute=True, confirm="0" * 12, enabled=True).status, "refused")
        self.assertEqual(len(self.host.writes), writes)

    def test_every_crash_boundary_rolls_back_and_frees_the_journal(self):
        for at in range(1, 8):
            for after_effect in (False, True):
                with self.subTest(at=at, after_effect=after_effect):
                    self.setUp()
                    self.crash_install(at, after_effect)
                    out = self.recover(execute=True, confirm=self.confirm(), enabled=True)
                    self.assertEqual(out.status, "recovered_quarantined", out.lines)
                    self.assert_clean()
                    self.assertFalse(os.path.exists(self.journal_dir))
                    self.assertFalse(os.path.exists(inst.bundle_path(self.journal_dir)))
                    self.assertEqual(len(list(pathlib.Path(self.tmp.name).glob("journal*.recovered-*"))), 2)
                    self.host.writes.clear()
                    self.assertEqual(self.apply().status, "verified_quarantined")

    def test_a_crashed_recovery_can_be_resumed(self):
        self.crash_install(7, True)
        confirm = self.confirm()
        real = self.host.command
        seen = []

        def command(argv):
            if is_write(argv):
                seen.append(argv)
                if len(seen) == 3:
                    real(argv)
                    raise Crash()
            return real(argv)
        self.host.command = command
        with self.assertRaises(Crash):
            self.recover(execute=True, confirm=confirm, enabled=True)
        self.host.command = real
        out = self.recover(execute=True, confirm=self.confirm(), enabled=True)
        self.assertEqual(out.status, "recovered_quarantined", out.lines)
        self.assert_clean()

    def test_a_verified_install_can_be_undone(self):
        self.assertEqual(self.apply().status, "verified_quarantined")
        out = self.recover(execute=True, confirm=self.confirm(), enabled=True)
        self.assertEqual(out.status, "recovered_quarantined", out.lines)
        self.assert_clean()

    def test_refusals_leave_the_host_untouched(self):
        cases = {
            "quarantine": lambda: self.host.quarantine_tables.clear(),
            "marker": lambda: self.patch(gate, "_trusted_file", lambda *a: False),
            "endpoint": lambda: self.host.containers[self.host.ids["backend_id"]]["State"].update(StartedAt="2026-12-22T02:00:00Z"),
            "gateway started": lambda: self.host.containers[self.host.ids["gateway_id"]]["State"].update(Status="exited"),
            "unrelated filter drift": lambda: setattr(self.host, "filter", self.host.filter + "-A UFW -j ACCEPT\n"),
            "unrecorded change": lambda: self.host.ns_tables.clear(),
            "edited bundle": self.edit_bundle,
        }
        for name, break_it in cases.items():
            with self.subTest(name):
                self.setUp()
                self.crash_install(5, True)
                confirm = self.confirm()
                break_it()
                state = (self.host.filter, dict(self.host.host_tables), dict(self.host.ns_tables), len(self.host.writes))
                out = self.recover(execute=True, confirm=confirm, enabled=True)
                self.assertEqual(out.status, "refused", out.lines)
                self.assertEqual((self.host.filter, self.host.host_tables, self.host.ns_tables, len(self.host.writes)), state)
                self.assertTrue(os.path.exists(self.journal_dir))

    def edit_bundle(self):
        path = pathlib.Path(inst.bundle_path(self.journal_dir))
        data = path.read_text().replace('"activation":["', '"activation":["0', 1)
        path.chmod(0o600)
        path.write_text(data)

    def test_drift_during_recovery_stops_it(self):
        self.crash_install(7, True)
        confirm = self.confirm()
        real = self.host.command

        def command(argv):
            result = real(argv)
            if is_write(argv):
                self.host.containers[self.host.ids["backend_id"]]["State"]["StartedAt"] = "2026-12-22T03:00:00Z"
            return result
        self.host.command = command
        before = len(self.host.writes)
        out = self.recover(execute=True, confirm=confirm, enabled=True)
        self.assertEqual(out.status, "recovery_unverified", out.lines)
        self.assertEqual(len(self.host.writes), before + 1)
        self.assertIn("-A " + layout.CHAIN, self.host.filter)

    def test_drift_before_guard_removal_with_no_filter_steps_left(self):
        self.crash_install(2, True)
        confirm = self.confirm()
        real = journal.append

        def append(fd, bound, head, kind, phase):
            if kind == "recover":
                self.host.containers[self.host.ids["backend_id"]]["State"]["StartedAt"] = "2026-12-22T03:00:00Z"
            return real(fd, bound, head, kind, phase)
        self.patch(journal, "append", append)
        before = len(self.host.writes)
        out = self.recover(execute=True, confirm=confirm, enabled=True)
        self.assertEqual(out.status, "recovery_unverified", out.lines)
        self.assertEqual(len(self.host.writes), before)

    def test_a_leftover_bundle_alone_blocks_a_new_install(self):
        pathlib.Path(inst.bundle_path(self.journal_dir)).write_text("{}")
        self.assertEqual(self.apply().status, "refused")
        self.assertEqual(self.host.writes, [])


if __name__ == "__main__":
    unittest.main()
