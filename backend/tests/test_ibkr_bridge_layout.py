"""Offline filter snapshot tests; actual canonicalization is tested in the lab."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_bridge_layout as layout

BEFORE = """-P INPUT ACCEPT
-P FORWARD DROP
-P OUTPUT ACCEPT
-N DOCKER-FORWARD
-N DOCKER-USER
-N UFW
-A FORWARD -j DOCKER-USER
-A FORWARD -j DOCKER-FORWARD
-A FORWARD -j UFW
-A DOCKER-USER -i unrelated -j RETURN
"""
OWN = f"""-N {layout.CHAIN}
-A {layout.CHAIN} -i a -j ACCEPT
-A {layout.CHAIN} -i b -j ACCEPT
-A {layout.CHAIN} -j DROP
"""
INSTALLED = (BEFORE.replace("-N UFW", "-N UFW\n" + OWN.splitlines()[0])
             .replace("-A DOCKER-USER -i unrelated", layout.HOOK + "\n-A DOCKER-USER -i unrelated")
             + "\n".join(OWN.splitlines()[1:]) + "\n")


class LayoutTests(unittest.TestCase):
    def test_scope_and_stable_digest(self):
        digest = layout.verify_installed(BEFORE, INSTALLED, OWN)
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, layout.verify_installed(BEFORE, INSTALLED, OWN))
        self.assertFalse(layout.ACTIVATION_AUTHORIZED)
        self.assertIsNone(layout.verify_removed(BEFORE, BEFORE))

    def test_reject_preexisting_and_malformed_layouts(self):
        for snapshot in ("", None, BEFORE.replace("FORWARD DROP", "FORWARD ACCEPT"),
                         BEFORE.replace("-A FORWARD -j DOCKER-USER\n", ""),
                         BEFORE.replace("-A FORWARD -j DOCKER-USER", "-A FORWARD -j UFW\n-A FORWARD -j DOCKER-USER"),
                         BEFORE + "-A FORWARD -j DOCKER-USER\n",
                         BEFORE + f"-N {layout.CHAIN}\n", BEFORE + "-N UFW\n", BEFORE + "junk\n"):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                layout.baseline(snapshot)

    def test_refuse_unrelated_mutation_and_duplicate_hook(self):
        for after in (INSTALLED.replace("-i unrelated", "-i another"),
                      INSTALLED + layout.HOOK + "\n", INSTALLED.replace(layout.HOOK + "\n", ""),
                      INSTALLED.replace(layout.HOOK, "-A DOCKER-USER -j RETURN\n" + layout.HOOK),
                      INSTALLED + "-A UFW -j ACCEPT\n"):
            with self.subTest(after=after), self.assertRaises(ValueError):
                layout.verify_installed(BEFORE, after, OWN)

    def test_refuse_child_rule_mutation_order_and_extra_rule(self):
        first, second = OWN.splitlines()[1:3]
        for after in (INSTALLED.replace(first, first.replace("ACCEPT", "DROP")),
                      INSTALLED.replace(first + "\n" + second, second + "\n" + first),
                      INSTALLED + f"-A {layout.CHAIN} -j ACCEPT\n",
                      INSTALLED.replace(f"-A {layout.CHAIN} -j DROP\n", "")):
            with self.subTest(after=after), self.assertRaises(ValueError):
                layout.verify_installed(BEFORE, after, OWN)

    def test_rollback_must_exactly_restore(self):
        for observed in (INSTALLED, BEFORE.replace("-i unrelated", "-i another")):
            with self.assertRaises(ValueError):
                layout.verify_removed(BEFORE, observed)
