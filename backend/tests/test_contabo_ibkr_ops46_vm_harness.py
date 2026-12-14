import copy
import pathlib
import sys
import unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]/"deploy"/"contabo"))
from ibkr_ops46_vm_harness import verify

class RebootEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.records=[dict(phase=p,boot_id=f"00000000-0000-4000-8000-00000000000{i}",no_external_nic=True,policy_verified=True,guard_ready=True,allowed_tcp=True,denied_tcp=True) for i,p in enumerate(("before","after","invalid-policy"),1)]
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
