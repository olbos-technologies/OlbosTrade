"""The disabled boot-time quarantine: drop-only, never Docker, never reports success without a readback."""
import configparser
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

CONTABO = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"
sys.path.insert(0, str(CONTABO))
import quarantine_apply as qa
import quarantine_boot as boot


class Host:
    def __init__(self, present=False, load_works=True):
        self.present, self.load_works, self.calls = present, load_works, []
        self.expected_ok = True
        self.fingerprint, self.unreadable = "f" * 64, None

    def read(self, argv):
        self.calls.append(argv)
        ok = SimpleNamespace(returncode=0, stdout="table", stderr="")
        missing = SimpleNamespace(returncode=1, stdout="", stderr="Error: No such file or directory")
        if argv[0] == "unshare":
            return ok
        if argv[:2] == ["nft", "-f"]:
            self.present = self.present or self.load_works
            return ok if self.load_works else missing
        if self.unreadable and argv[-2:] == list(self.unreadable):
            return SimpleNamespace(returncode=1, stdout="", stderr="Error: Operation not permitted")
        return ok if self.present else missing

    @property
    def loads(self):
        return [c for c in self.calls if c[:2] == ["nft", "-f"]]


class BootTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("expected_fingerprint", lambda read, path: "f" * 64 if self.host.expected_ok else None),
                            ("installed_fingerprint", lambda read: self.host.fingerprint if self.host.present else None)):
            patcher = mock.patch.object(qa, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.host, self.lines = Host(), []

    def run_boot(self, **kw):
        return boot.boot(self.host.read, run_dir=self.tmp.name + "/run", say=self.lines.append, **kw)

    def test_disabled_by_default_and_touches_nothing(self):
        self.assertFalse(boot.BOOT_QUARANTINE_ENABLED)
        self.assertEqual(self.run_boot(), boot.EXIT_DISABLED)
        self.assertEqual(self.host.calls, [])

    def test_loads_verifies_and_only_uses_nft(self):
        self.assertEqual(self.run_boot(enabled=True), boot.EXIT_PRESENT)
        self.assertEqual(len(self.host.loads), 1)
        for argv in self.host.calls:
            self.assertIn(argv[0], ("nft", "unshare"), argv)
            self.assertNotIn("delete", argv)
            self.assertNotIn("docker", " ".join(argv))

    def test_already_present_is_left_alone(self):
        self.host.present = True
        self.assertEqual(self.run_boot(enabled=True), boot.EXIT_PRESENT)
        self.assertEqual(self.host.loads, [])

    def test_failures_are_never_success_and_never_remove_anything(self):
        self.host.load_works = False
        self.assertEqual(self.run_boot(enabled=True), boot.EXIT_UNVERIFIED)
        self.assertEqual(len(self.host.loads), 2)
        self.assertFalse(any("delete" in c for c in self.host.calls))
        self.host = Host()
        self.host.expected_ok = False
        self.assertEqual(self.run_boot(enabled=True), boot.EXIT_UNVERIFIED)
        self.assertEqual(self.host.loads, [])

        def broken(argv):
            raise OSError("no nft")
        self.host = Host()
        self.host.read = broken
        self.assertEqual(self.run_boot(enabled=True), boot.EXIT_UNVERIFIED)

    def test_tables_that_load_but_read_back_wrong_are_never_success(self):
        for name, broken in (("wrong fingerprint", dict(fingerprint="0" * 64)),
                             ("one table unreadable", dict(unreadable=qa.TABLES[1]))):
            with self.subTest(name):
                self.host = Host()
                vars(self.host).update(broken)
                self.assertEqual(self.run_boot(enabled=True), boot.EXIT_UNVERIFIED)
                self.assertEqual(len(self.host.loads), 2)                 # once, and one retry
                for argv in self.host.calls:
                    self.assertIn(argv[0], ("nft", "unshare"), argv)
                    self.assertNotIn("delete", argv)

    def test_unit_is_ordered_before_docker_and_cannot_block_or_start_it(self):
        unit = configparser.ConfigParser(strict=False, interpolation=None)
        unit.optionxform = str
        unit.read_string((CONTABO / "olbos-quarantine.service").read_text())
        before = unit["Unit"]["Before"].split()
        for name in ("docker.service", "docker.socket", "network-pre.target"):
            self.assertIn(name, before)
        self.assertIn("nftables.service", unit["Unit"]["After"].split())      # its "flush ruleset" runs first
        for key in ("Requires", "RequiredBy", "BindsTo", "Requisite"):
            self.assertNotIn(key, unit["Unit"])
            self.assertNotIn(key, unit["Install"])
        self.assertEqual(unit["Service"]["Type"], "oneshot")
        self.assertNotIn("RemainAfterExit", unit["Service"])     # a later Docker start runs it again
        self.assertEqual(unit["Install"]["WantedBy"].split(),
                         ["multi-user.target", "docker.service", "docker.socket"])
        self.assertEqual(unit["Service"]["ExecStart"],
                         "/usr/bin/python3 -I /usr/local/lib/olbos/contabo/quarantine_boot.py")
        self.assertNotIn("ExecStop", unit["Service"])

    def test_the_script_imports_under_isolated_mode(self):
        import subprocess
        out = subprocess.run([sys.executable, "-I", str(CONTABO / "quarantine_boot.py")], capture_output=True, text=True)
        self.assertNotIn("ModuleNotFoundError", out.stderr)
        self.assertIn(out.returncode, (boot.EXIT_DISABLED, boot.EXIT_UNVERIFIED), out.stderr)


if __name__ == "__main__":
    unittest.main()
