import copy
import json
import pathlib
import sys
import unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]/"deploy"/"contabo"))
from ibkr_ops46_vm_harness import parse_serial, verify

class RebootEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.records=[dict(phase=p,boot_id=f"00000000-0000-4000-8000-00000000000{i}",no_external_nic=True,policy_verified=True,guard_ready=True,allowed_tcp=True,denied_tcp=True,workload_started=True,policy_sha256="a"*64,firewall_sha256="b"*64) for i,p in enumerate(("before","after","invalid-policy"),1)]
        self.records[2].update(workload_started=False,policy_rejected=True)
    def test_valid_shape_only(self):
        self.assertTrue(verify(self.records))
    def test_missing_phase(self):
        with self.assertRaises(ValueError):verify(self.records[:2])
    def test_duplicate_boot(self):
        self.records[1]["boot_id"]=self.records[0]["boot_id"]
        with self.assertRaises(ValueError):verify(self.records)
    def test_invalid_uuid(self):
        self.records[1]["boot_id"]="-"*36
        with self.assertRaises(ValueError):verify(self.records)
    def test_no_positive_control(self):
        self.records[1]["allowed_tcp"]=False
        with self.assertRaises(ValueError):verify(self.records)
    def test_invalid_policy_started(self):
        self.records[2]["workload_started"]=True
        with self.assertRaises(ValueError):verify(self.records)
    def test_external_nic(self):
        self.records[0]["no_external_nic"]=False
        with self.assertRaises(ValueError):verify(self.records)

    def test_actual_console_prompt_format(self):
        lines=["runnervmdxvd2 login: OPS46_EVIDENCE "+json.dumps(r) if i<2 else "OPS46_EVIDENCE "+json.dumps(r) for i,r in enumerate(self.records)]
        self.assertTrue(verify(parse_serial("\r\n".join(lines))))

    def test_malformed_evidence(self):
        for line in ("OPS46_EVIDENCE {bad}", "unexpected OPS46_EVIDENCE {}"):
            with self.subTest(line=line),self.assertRaises(ValueError):parse_serial(line)

    def test_duplicate_record(self):
        with self.assertRaises(ValueError):verify(self.records+[self.records[0]])

    def test_wrong_order(self):
        with self.assertRaises(ValueError):verify(self.records[::-1])

    def test_fingerprint_mismatch(self):
        for key in ("policy_sha256","firewall_sha256"):
            with self.subTest(key=key):
                records=copy.deepcopy(self.records)
                records[1][key]="f"*64
                with self.assertRaises(ValueError):verify(records)

    def test_missing_or_invalid_fingerprint(self):
        for key in ("policy_sha256","firewall_sha256"):
            for bad in (None,"not-a-digest"):
                with self.subTest(key=key,bad=bad):
                    records=copy.deepcopy(self.records)
                    records[0][key]=bad
                    with self.assertRaises(ValueError):verify(records)

    def test_valid_boot_must_start_workload(self):
        self.records[0]["workload_started"]=False
        with self.assertRaises(ValueError):verify(self.records)
