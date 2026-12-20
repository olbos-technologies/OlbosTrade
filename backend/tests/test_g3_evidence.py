import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
from ibkr_g3_evidence import CONTROL, PRIMARY, review_capture


def query(name, proto="UDP"):
    labels = b"".join(bytes([len(p)]) + p.encode() for p in name.split("."))
    return proto + " " + (bytes.fromhex("000001000001000000000000") + labels + bytes.fromhex("0000010001")).hex()


class TestEvidence(unittest.TestCase):
    controls = [query(CONTROL), query(CONTROL, "TCP")]
    records = [{"hostname": PRIMARY, "ipv4": "8.17.22.31"}]

    def test_controls_do_not_approve_names(self):
        self.assertEqual(review_capture(self.controls, [], self.records),
                         {"result": "controls_only", "candidate_hosts": [], "activation": False})
        with self.assertRaises(ValueError):
            review_capture(self.controls[:1], [query(PRIMARY)], self.records)

    def test_candidate_is_offline_only(self):
        result = review_capture(self.controls, [query(PRIMARY), query(PRIMARY, "TCP")], self.records)
        self.assertEqual(result["candidate_hosts"], ["cdc1.ibllc.com:8.17.22.31"])
        self.assertFalse(result["activation"])

    def test_drift_or_malformed_capture(self):
        for record in [query("other.invalid"), query(CONTROL), "UDP 00", query(PRIMARY)+"00",
                       query(PRIMARY)[:-8]+"001c0001", query(PRIMARY).replace("00000100", "00008100", 1)]:
            with self.assertRaises(ValueError):
                review_capture(self.controls, [query(PRIMARY), record], self.records)
        for records in [[], self.records*2, [{"hostname": PRIMARY, "ipv4": "8.8.8.8"}]]:
            with self.assertRaises(ValueError):
                review_capture(self.controls, [query(PRIMARY)], records)
