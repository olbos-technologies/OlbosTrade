import copy
import pathlib
import sys
import unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]/"deploy"/"contabo"))
from ibkr_ops46_endpoint import render,validate,verify_start

class EndpointContract(unittest.TestCase):
    def setUp(self):
        self.expected={role:dict(id=str(i)*64,network="a"*64,endpoint=str(i+2)*64,veth=role+"h",mac=f"02:00:00:00:00:0{i}",ip=f"10.46.2.{i}") for role,i in (("diag",1),("gateway",2))}
    def test_rules(self):
        rules=render(self.expected,copy.deepcopy(self.expected),"lab46")
        self.assertIn('iifname "diagh" oifname "gatewayh" ether saddr 02:00:00:00:00:01',rules)
        self.assertIn("tcp dport 4004 ct state { new, established }",rules)
        self.assertIn("tcp sport 4004 ct state established",rules)
        self.assertEqual(rules.count("counter drop"),2)
    def test_drift(self):
        for key in self.expected["diag"]:
            actual=copy.deepcopy(self.expected)
            actual["diag"][key]="changed"
            with self.assertRaises(ValueError): validate(self.expected,actual)
        for role in ("diag","gateway"):
            actual=copy.deepcopy(self.expected);del actual[role]
            with self.assertRaises(ValueError): validate(self.expected,actual)
        actual=copy.deepcopy(self.expected);actual["stranger"]=actual["diag"]
        with self.assertRaises(ValueError): validate(self.expected,actual)
    def test_startup_fail_closed(self):
        self.assertTrue(verify_start("b"*64,"b"*64,self.expected,self.expected,True))
        for expected,actual,ready in (("","",True),("b"*64,"c"*64,True),("b"*64,"b"*64,False)):
            with self.assertRaises(ValueError): verify_start(expected,actual,self.expected,self.expected,ready)
