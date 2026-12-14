"""Monitor failure paths; never call Docker or nft in unit tests."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch, Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy/contabo"))
import ibkr_guard as g


class GuardTests(unittest.TestCase):
    def test_counter_changes_not_rule_changes(self):
        a = {"nftables": [{"rule": {"expr": [{"counter": {"packets": 1, "bytes": 2}},
                                             {"drop": None}], "handle": 1}}]}
        b = {"nftables": [{"rule": {"expr": [{"counter": {"packets": 9, "bytes": 99}},
                                             {"drop": None}], "handle": 2}}]}
        self.assertEqual(g.fingerprint(a), g.fingerprint(b))
        b["nftables"][0]["rule"]["expr"][1] = {"accept": None}
        self.assertNotEqual(g.fingerprint(a), g.fingerprint(b))

    def test_guard_kills_on_drift_or_read_failure(self):
        cid = "a"*64
        expected = {f+"/"+t: "hash" for f,t in g.TABLES}
        for value in ({}, OSError("missing table"), ValueError("unexpected attachment")):
            kill = Mock()
            with patch.object(g, "snapshot", side_effect=value if isinstance(value, Exception) else None,
                              return_value=value):
                with self.assertRaises(RuntimeError):
                    g.verify_once(cid, expected, kill=kill)
                kill.assert_called_once_with(cid)
        kill = Mock()
        with patch.object(g, "snapshot", return_value=expected):
            g.verify_once(cid, expected, kill=kill)
        kill.assert_not_called()

    def test_bad_identity_rejected(self):
        kill = Mock()
        with self.assertRaises(ValueError):
            g.verify_once("gateway", {}, kill=kill)
        kill.assert_not_called()
