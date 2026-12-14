"""Mandatory packet test of OPS46 renderer; synthetic endpoints only."""
import copy
import json
import os
import select
import subprocess
import sys
import tempfile
from pathlib import Path
from ibkr_network_lab import ip, link, ns, probe, SERVER, run
from ibkr_ops46_endpoint import render, validate
from ibkr_guard import fingerprint
from ibkr_ops46_supervisor import supervise_once, install_policy

def main():
    if os.geteuid()!=0 or os.readlink("/proc/self/ns/net")==os.readlink("/proc/1/ns/net"):
        raise RuntimeError("isolated network required")
    if {x["ifname"] for x in json.loads(run("ip","-j","link",capture_output=True).stdout)}!={"lo"}:
        raise RuntimeError("unexpected interfaces")
    names=("diag","gateway","stranger")
    servers=[]
    def mac(name):
        return json.loads(run("ip","-n",name,"-j","link","show","dev",name+"p",capture_output=True).stdout)[0]["address"]
    def snapshot():
        return {name:dict(id=str(i)*64,network="a"*64,endpoint=str(i+3)*64,veth=name+"h",mac=mac(name),ip=f"10.46.2.{i}") for name,i in (("diag",2),("gateway",3))}
    def hashes():
        return fingerprint(json.loads(run("nft","-j","list","table","bridge","ops46_endpoint",capture_output=True).stdout))
    try:
        ip("link","add","lab46","type","bridge")
        ip("link","set","lab46","up")
        for i,name in enumerate(names,2):
            link(name,"lab46",f"10.46.2.{i}/24")
        for name,addr,port in (("gateway","10.46.2.3",4004),("gateway","10.46.2.3",443),("diag","10.46.2.2",4004)):
            p=subprocess.Popen(ns(name,sys.executable,"-u","-c",SERVER,addr,str(port)),stdout=subprocess.PIPE,text=True)
            servers.append(p)
            if not select.select([p.stdout],[],[],5)[0] or p.stdout.readline().strip()!="ready":
                raise RuntimeError("listener failed")
        cases=[("diag","10.46.2.3",4004,True),("diag","10.46.2.3",443,False),("stranger","10.46.2.3",4004,False),("gateway","10.46.2.2",4004,False)]
        for a,b,c,_ in cases: probe(a,b,c,True)
        for a,b,addr in (("diag","gateway","10.46.2.3"),("gateway","diag","10.46.2.2"),("stranger","gateway","10.46.2.3")):
            ip("-n",a,"neigh","replace",addr,"lladdr",mac(b),"nud","permanent","dev",a+"p")
        expected=snapshot()
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"policy.nft";path.write_text(render(expected,snapshot(),"lab46"))
            path.chmod(0o600)
            import hashlib
            digest=hashlib.sha256(path.read_bytes()).hexdigest()
            install_policy(path,digest,lambda text:run("nft","-c","-f","-",input=text),lambda text:run("nft","-f","-",input=text))
            baseline=hashes()
            for case in cases: probe(*case)
            print("PASS OPS46 actual rendered MAC/IP/veth TCP policy",flush=True)
            # Actual MAC drift on the authorized interface, not a forged snapshot.
            ip("-n","diag","link","set","dev","diagp","address","02:46:00:00:00:99")
            probe("diag","10.46.2.3",4004,False)
            killed=[]
            try:
                supervise_once(expected,baseline,snapshot,hashes,lambda:killed.append(True))
            except RuntimeError:
                assert killed==[True]
            else: raise AssertionError("membership drift accepted")
            print("PASS actual endpoint MAC drift rejected",flush=True)
            ip("-n","diag","link","set","dev","diagp","address",expected["diag"]["mac"])
            # Re-pin the synthetic L2 topology after changing the MAC. Do not
            # change the approved policy or accept a timeout as recovery.
            run("bridge","fdb","replace",expected["diag"]["mac"],"dev","diagh","master","static")
            run("bridge","fdb","replace",expected["gateway"]["mac"],"dev","gatewayh","master","static")
            ip("-n","gateway","neigh","replace","10.46.2.2","lladdr",expected["diag"]["mac"],"nud","permanent","dev","gatewayp")
            ip("-n","diag","neigh","replace","10.46.2.3","lladdr",expected["gateway"]["mac"],"nud","permanent","dev","diagp")
            assert hashes()==baseline
            probe("diag","10.46.2.3",4004,True)
            run("nft","add","rule","bridge","ops46_endpoint","forward","counter","drop")
            try:
                supervise_once(expected,baseline,snapshot,hashes,lambda:killed.append(True))
            except RuntimeError:
                assert killed==[True,True]
            else: raise AssertionError("tampering accepted")
            print("PASS actual firewall tamper invokes containment callback",flush=True)
    finally:
        for p in servers:
            p.terminate();p.wait(timeout=5)
        for name in names:
            subprocess.run(["ip","netns","delete",name],capture_output=True)

if __name__=="__main__":
    main()
