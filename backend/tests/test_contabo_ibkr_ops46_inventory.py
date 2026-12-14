import copy
import pathlib
import sys
import unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]/"deploy"/"contabo"))
from ibkr_ops46_inventory import collect

class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.n="a"*64
        self.roles={"diag":"b"*64,"gateway":"c"*64}
        self.net=dict(Id=self.n,Driver="bridge",Scope="local",Internal=True,EnableIPv6=False,Options={"com.docker.network.bridge.name":"lab46"},Containers={})
        self.cs={};self.host=[];self.peers={}
        for i,cid in enumerate(self.roles.values(),2):
            mac=f"02:00:00:00:00:0{i}";ip=f"10.46.2.{i}";eid=str(i)*64
            self.net["Containers"][cid]=dict(EndpointID=eid,MacAddress=mac,IPv4Address=ip+"/24")
            self.cs[cid]=dict(Id=cid,State=dict(Running=True,Pid=100+i),HostConfig=dict(RestartPolicy=dict(Name="no")),NetworkSettings=dict(Networks={"lab":dict(NetworkID=self.n,EndpointID=eid,MacAddress=mac,IPAddress=ip)}))
            self.host.append(dict(ifindex=i,link_index=i+10,master="lab46",ifname=f"veth{i}",linkinfo=dict(info_kind="veth")))
            self.peers[100+i]=[dict(ifindex=i+10,link_index=i,address=mac,addr_info=[dict(family="inet",local=ip)])]
    def collect(self):
        return collect(self.n,"lab46",self.roles,lambda _:self.net,lambda c:self.cs[c],lambda:self.host,lambda p:self.peers[p])
    def test_exact(self):
        self.assertEqual(self.collect()["diag"]["veth"],"veth2")
    def test_extra_member(self):
        self.net["Containers"]["d"*64]={}
        with self.assertRaises(ValueError):self.collect()
    def test_peer_mismatch(self):
        self.host[0]["link_index"]=999
        with self.assertRaises(ValueError):self.collect()
    def test_endpoint_mismatch(self):
        self.cs[self.roles["diag"]]["NetworkSettings"]["Networks"]["lab"]["EndpointID"]="f"*64
        with self.assertRaises(ValueError):self.collect()
    def test_network_drift(self):
        self.net["Internal"]=False
        with self.assertRaises(ValueError):self.collect()
