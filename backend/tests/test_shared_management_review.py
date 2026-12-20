import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
from shared_management_review import review


def peer(n, name, risks):
    return dict(id=str(n)*64, name=name, image_id="a"*64, config_sha256="b"*64, risks=risks)


class SharedTrustTests(unittest.TestCase):
    def setUp(self):
        self.peers = [peer(1, "management", ["docker_socket"]),
                      peer(2, "application", [])]
        self.approved = [{**self.peers[0], "role": "trusted_infrastructure_management"}]

    def test_exact_match_is_not_authority(self):
        result = review(self.peers, copy.deepcopy(self.peers), self.approved)
        self.assertTrue(result["reviewed_management_matches"])
        self.assertFalse(result["startup_authorized"])
        self.assertFalse(result["cutover_authorized"])

    def test_unknown_peer_or_drift_refuses(self):
        for key, value in (("id", "3"*64), ("name", "lookalike"), ("image_id", "c"*64),
                           ("config_sha256", "d"*64), ("risks", ["docker_socket", "host_pid"]),
                           ("risks", ["unrecognized_risk"])):
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(self.peers)
                changed[0][key] = value
                self.assertFalse(review(changed, changed, self.approved)["reviewed_management_matches"])
                self.assertFalse(review(self.peers, changed, self.approved)["inventory_consistent"])

    def test_extra_risky_peer_refuses(self):
        peers = self.peers + [peer(3, "unexpected", ["privileged"])]
        self.assertFalse(review(peers, peers, self.approved)["reviewed_management_matches"])

    def test_empty_missing_or_duplicate_records_refuse(self):
        for peers in ([], None, [self.peers[0], self.peers[0]], [{"name":"management"}]):
            self.assertFalse(review(peers, peers, self.approved)["inventory_consistent"])

    def test_name_only_approval_refuses(self):
        self.assertFalse(review(self.peers, self.peers, [{"name":"management", "role":"trusted_infrastructure_management"}])["reviewed_management_matches"])

    def test_ordinary_peer_changes_refuse(self):
        changed = copy.deepcopy(self.peers)
        changed[1]["config_sha256"] = "c"*64
        self.assertFalse(review(self.peers, changed, self.approved)["inventory_consistent"])
