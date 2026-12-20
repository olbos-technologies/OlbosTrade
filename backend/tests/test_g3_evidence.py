import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
from ibkr_g3_evidence import review_capture, review_primary_capture, review_seed_experiment
from ibkr_vendor_dns_lab import IMAGE, VENDOR_APPROVAL, VENDOR_CMD, WINDOW_SECONDS, decode_record, seed_summary

PRIMARY = "cdc1.ibllc.com"
SHA = "a" * 40
RUN = "1234"


class TestEvidence(unittest.TestCase):
    def setUp(self):
        self.report = dict(names=[PRIMARY], protocols=["UDP"], queries=4, malformed=0,
                           qtypes={PRIMARY: ["A", "AAAA"]}, window_seconds=WINDOW_SECONDS,
                           vendor_cmd=VENDOR_CMD, processes=["PID USER COMMAND"],
                           seed=seed_summary("none", None), jts_peer_region_after=[],
                           provenance=dict(image=IMAGE, run_id=RUN, sha=SHA,
                                           approval=VENDOR_APPROVAL, attempt="1", ref="refs/heads/main"))
        self.records = [dict(hostname=PRIMARY, ipv4="8.17.22.31", g2_verified=True,
                             evidence="synthetic independent G2 fixture")]

    def review(self, **kwargs):
        return review_capture(self.report, self.records, **{**dict(run_id=RUN, sha=SHA, conclusion="success"), **kwargs})

    def test_real_schema_a_aaaa(self):
        r = self.review()
        self.assertEqual(r["candidate_hosts"], ["cdc1.ibllc.com:8.17.22.31"])
        self.assertEqual(r["result"], "candidate_only")
        self.assertIs(r["activation"], False)

    def test_unknown_names_and_types_visible_never_mapped(self):
        self.report["names"].append("unknown.invalid")
        self.report["qtypes"]["unknown.invalid"] = ["A"]
        self.report["queries"] += 1
        self.assertEqual(self.review()["unreviewed_names"], ["unknown.invalid"])
        self.assertEqual(self.review()["candidate_hosts"], [])
        self.report["qtypes"][PRIMARY].append("TYPE99")
        self.report["queries"] += 1
        self.assertEqual(self.review()["candidate_hosts"], [])
        self.assertEqual(self.review()["result"], "review_required")

    def test_provenance_fields_must_match(self):
        original = copy.deepcopy(self.report)
        for key in original["provenance"]:
            self.report = copy.deepcopy(original)
            self.report["provenance"][key] = "bad"
            with self.assertRaises(ValueError):
                self.review()

    def test_missing_failed_or_empty_capture(self):
        self.assertEqual(self.review(conclusion="failure")["result"], "inconclusive")
        self.report.update(names=[], protocols=[], queries=2, qtypes={})
        self.assertEqual(self.review()["result"], "inconclusive")
        self.report = None
        self.assertEqual(self.review()["result"], "inconclusive")

    def test_malformed_or_unverified_record(self):
        self.report["malformed"] = 1
        self.report["queries"] += 1
        self.assertEqual(self.review()["candidate_hosts"], [])
        self.report["malformed"] = 0
        self.records[0]["g2_verified"] = False
        with self.assertRaises(ValueError):
            self.review()
        self.records = []
        self.assertEqual(self.review()["unreviewed_names"], [PRIMARY])

    def test_bad_summary_counts_or_types(self):
        for field, bad in (("queries", True), ("queries", 2), ("protocols", ["ICMP"]),
                           ("names", [PRIMARY, PRIMARY]), ("qtypes", {PRIMARY: [1]})):
            saved = self.report[field]
            self.report[field] = bad
            with self.assertRaises(ValueError):
                self.review()
            self.report[field] = saved

    def test_wire_trailing_bytes_or_non_in_class_rejected(self):
        wire = "UDP 00000100000100000000000003666f6f0000010001"
        self.assertEqual(decode_record(wire), ("UDP", "foo"))
        for bad in (wire+"00", wire[:-4]+"0002", wire.replace("00000100","00008100",1)):
            with self.assertRaises(ValueError):
                decode_record(bad)

    def test_seed_run_and_readback_bound(self):
        self.report["seed"] = seed_summary("seeded", "Logon")
        self.report["jts_peer_region_after"] = ["Peer=cdc1.ibllc.com:4001", "Region=usr"]
        with self.assertRaises(ValueError):
            self.review()
        self.assertEqual(self.review(seed_peer="seeded", seed_section="Logon")["result"], "candidate_only")
        with self.assertRaises(ValueError):
            self.review(seed_peer="seeded", seed_section="Communication")
        self.report["jts_peer_region_after"] = ["secret=value"]
        with self.assertRaises(ValueError):
            self.review(seed_peer="seeded", seed_section="Logon")

    def test_reviewed_primary_file_binding(self):
        primary = [{"hostname": PRIMARY, "ipv4": "8.17.22.31"}]
        kwargs = dict(run_id=RUN, sha=SHA, conclusion="success")
        self.assertEqual(review_primary_capture(self.report, primary, self.records, **kwargs)["result"], "candidate_only")
        for wrong in ([], [{"hostname": PRIMARY, "ipv4": "8.17.22.32"}], primary * 2):
            with self.assertRaises(ValueError):
                review_primary_capture(self.report, wrong, self.records, **kwargs)


    def test_seeded_missing_duplicate_or_wrong_readback_refuses(self):
        self.report["seed"] = seed_summary("seeded", "Communication")
        for lines in ([], ["Peer=cdc1.ibllc.com:4001"], ["Peer=ndc1.ibllc.com:4001", "Region=usr"],
                      ["Peer=cdc1.ibllc.com:4001", "Region=usr", "Region=usr"]):
            self.report["jts_peer_region_after"] = lines
            with self.assertRaises(ValueError):
                self.review(seed_peer="seeded", seed_section="Communication")

    def test_regional_experiment_is_not_allowlist_or_live_login(self):
        seeded = copy.deepcopy(self.report)
        seeded["seed"] = seed_summary("seeded", "Communication")
        seeded["jts_peer_region_after"] = ["Peer=cdc1.ibllc.com:4001", "Region=usr"]
        seeded["provenance"]["run_id"] = "5678"
        seeded["names"].append("api.ibkr.com")
        seeded["qtypes"]["api.ibkr.com"] = ["A"]
        seeded["queries"] += 1
        self.report["names"] = ["ndc1.ibllc.com"]
        self.report["qtypes"] = {"ndc1.ibllc.com": ["A", "AAAA"]}
        kwargs = dict(baseline_run=dict(run_id=RUN, sha=SHA, conclusion="success"),
                      seeded_run=dict(run_id="5678", sha=SHA, conclusion="success"), capture_code_unchanged=True)
        primary = [{"hostname": PRIMARY, "ipv4": "8.17.22.31"}]
        result = review_seed_experiment(self.report, seeded, primary, self.records, **kwargs)
        self.assertTrue(result["regional_selection_observed"])
        self.assertFalse(result["activation"])
        self.assertFalse(result["live_login_verified"])
        self.assertEqual(result["candidate_hosts"], [])
        self.assertEqual(result["seeded_unreviewed_names"], ["api.ibkr.com"])
        with self.assertRaises(ValueError):
            review_seed_experiment(self.report, seeded, primary, self.records,
                                   **{**kwargs, "capture_code_unchanged": False})
        seeded["names"].append("ndc1.ibllc.com")
        seeded["qtypes"]["ndc1.ibllc.com"] = ["A"]
        seeded["queries"] += 1
        self.assertFalse(review_seed_experiment(self.report, seeded, primary, self.records, **kwargs)["regional_selection_observed"])
