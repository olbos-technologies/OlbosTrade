"""Offline tests for the read-only G4 host network facts collector. Runs no real commands."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import g4_host_netfacts as f
from ibkr_egress import BROKER, EGRESS


def cp(out="", rc=0):
    return subprocess.CompletedProcess([], rc, out, "")


NET_OK = {BROKER: "bridge local true false olbosibkr0 false 0", EGRESS: "bridge local false false olbosibkr1 false 0"}


def runner(nets=None, tables=None, version="27.3.1", fail=()):
    nets = NET_OK if nets is None else nets
    tables = [("inet", "olbos_ibkr_guard"), ("bridge", "olbos_ibkr_l2")] if tables is None else tables

    def run(argv):
        assert f.allowed(argv), argv
        if "version" in argv:
            return cp(version, 1 if "version" in fail else 0)
        if "inspect" in argv:
            return cp(nets[argv[-1]], 1 if "net" in fail else 0)
        body = [{"metainfo": {}}] + [{"table": {"family": a, "name": b}} for a, b in tables]
        return cp(json.dumps({"nftables": body}), 1 if "nft" in fail else 0)
    return run


def sysfs(values, modules="nf_tables 1 0\n"):
    d = pathlib.Path(tempfile.mkdtemp())
    root = d / "bridge"
    root.mkdir()
    for k, v in values.items():
        (root / k).write_text(v)
    (d / "modules").write_text(modules)
    return str(root), str(d / "modules")


ZERO = {k: "0\n" for k in f.SYSCTLS}


class NetFacts(unittest.TestCase):
    def test_verdicts(self):
        root, mods = sysfs(ZERO)
        lines, verdict = f.collect(runner(), root, mods)
        self.assertEqual(verdict, "NOT_SHOWN_TO_BLOCK")
        self.assertIn("nft table bridge olbos_ibkr_l2: present", lines)
        self.assertIn("network olbosibkr0: driver=bridge scope=local internal=true ipv6=false "
                      "bridge_name=olbosibkr0 icc=false members=0", lines)
        for key in f.SYSCTLS:
            root, mods = sysfs({**ZERO, key: "1\n"})
            self.assertEqual(f.collect(runner(), root, mods)[1], "BLOCKED", key)
        root, mods = sysfs({}, "br_netfilter 1 0\n")  # module loaded, files absent in this view
        self.assertEqual(f.collect(runner(), root, mods)[1], "NOT_SHOWN_TO_BLOCK")
        root, mods = sysfs({**ZERO, "bridge-nf-call-iptables": "junk"})
        self.assertEqual(f.collect(runner(), root, mods)[1], "UNKNOWN")
        self.assertEqual(f.collect(runner(), root, "/nonexistent")[1], "UNKNOWN")

    def test_unreadable_commands_never_look_fine(self):
        root, mods = sysfs(ZERO)
        for fail in ("version", "net", "nft"):
            lines, _ = f.collect(runner(fail=(fail,)), root, mods)
            self.assertTrue(any("unreadable" in x for x in lines), fail)
        lines, _ = f.collect(runner(nets={BROKER: "garbage", EGRESS: "a b c d e f x"}), root, mods)
        self.assertEqual(sum("unreadable" in x for x in lines), 2)
        lines, _ = f.collect(runner(version="not a version"), root, mods)
        self.assertIn("docker server version=unreadable", lines)
        lines, _ = f.collect(runner(tables=[]), root, mods)
        self.assertIn("nft table inet olbos_ibkr_guard: absent", lines)

    def test_malformed_nft_output_is_unreadable(self):
        root, mods = sysfs(ZERO)

        def bad(argv):
            return cp("not json") if argv[0] == "nft" else runner()(argv)
        lines, _ = f.collect(bad, root, mods)
        self.assertIn("nft tables: unreadable", lines)

    def test_output_has_no_free_text(self):
        root, mods = sysfs(ZERO)
        lines, _ = f.collect(runner(), root, mods)
        self.assertTrue(all(len(x) < 140 for x in lines))

    def test_only_fixed_commands_are_allowed(self):
        ok = f.DOCKER + ["network", "inspect", "-f", f.NET_FORMAT, BROKER]
        self.assertTrue(f.allowed(ok))
        for bad in (ok[:-1] + ["other"], f.DOCKER + ["network", "remove", BROKER], f.DOCKER + ["run", "x"],
                    ["docker", "ps"], ["nft", "-f", "x"], ["nft", "flush", "ruleset"],
                    f.DOCKER + ["version", "--format", "{{json .}}"], []):
            self.assertFalse(f.allowed(bad), bad)
        with self.assertRaises(PermissionError):
            f.run(["id"])
        with patch.object(f.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertEqual(f.run(["nft", "-j", "list", "tables"]).returncode, 124)

    def test_sysctl_reader(self):
        root, _ = sysfs({"a": "1\n", "b": "2\n"})
        self.assertEqual((f.read_sysctl("a", root), f.read_sysctl("b", root), f.read_sysctl("c", root)),
                         ("1", "unreadable", "absent"))

    def test_main_requires_root_and_maps_exit_codes(self):
        with patch("os.geteuid", return_value=1000):
            self.assertEqual(f.main(), 2)
        with patch("os.geteuid", return_value=0), patch.object(f, "collect", return_value=(["x"], "BLOCKED")):
            self.assertEqual(f.main(), 1)
        with patch("os.geteuid", return_value=0), patch.object(f, "collect", return_value=(["x"], "NOT_SHOWN_TO_BLOCK")):
            self.assertEqual(f.main(), 0)

    def test_no_mutation_in_source(self):
        src = pathlib.Path(f.__file__).read_text()
        for banned in ("os.system", "shell=True", "write_text", "sysctl -w", "iptables -"):
            self.assertNotIn(banned, src, banned)


if __name__ == "__main__":
    unittest.main()
