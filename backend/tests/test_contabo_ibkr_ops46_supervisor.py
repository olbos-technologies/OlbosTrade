import pathlib
import sys
import unittest
from unittest.mock import Mock
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]/"deploy"/"contabo"))
from ibkr_ops46_supervisor import supervise, supervise_once, install_policy

class SupervisorContract(unittest.TestCase):
    def setUp(self):
        self.expected={role:dict(id=str(i)*64,network="a"*64,endpoint=str(i+2)*64,veth=role+"h",mac=f"02:00:00:00:00:0{i}",ip=f"10.46.2.{i}") for role,i in (("diag",1),("gateway",2))}
    def test_exit_contains(self):
        contain=Mock()
        supervise(self.expected,"b"*64,lambda:self.expected,lambda:"b"*64,contain,lambda:False)
        contain.assert_called_once_with()
    def test_snapshot_failure_contains(self):
        contain=Mock()
        with self.assertRaises(RuntimeError):
            supervise_once(self.expected,"b"*64,Mock(side_effect=OSError),lambda:"b"*64,contain)
        contain.assert_called_once_with()
    def test_bad_fingerprint_contains(self):
        contain=Mock()
        with self.assertRaises(RuntimeError):
            supervise_once(self.expected,"b"*64,lambda:self.expected,lambda:"c"*64,contain)
        contain.assert_called_once_with()
    def test_missing_digest_never_loads(self):
        check,apply=Mock(),Mock()
        with self.assertRaises(ValueError):
            install_policy("/nonexistent","",check,apply)
        check.assert_not_called();apply.assert_not_called()
