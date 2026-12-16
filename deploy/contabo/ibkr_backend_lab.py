"""Synthetic OPS-4.5 network test, never a production policy installer."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from ibkr_network_lab import ip, link, ns, probe, SERVER, run

def main():
    if os.geteuid()!=0 or os.readlink("/proc/self/ns/net")==os.readlink("/proc/1/ns/net"):
        raise RuntimeError("isolated outer network namespace required")
    if {x["ifname"] for x in json.loads(run("ip","-j","link",capture_output=True).stdout)}!={"lo"}:
        raise RuntimeError("unexpected interfaces")
    names=("diag","gateway","stranger")
    servers=[]
    try:
        ip("link","add","lab45","type","bridge")
        ip("link","set","lab45","up")
        for name,addr in zip(names,("10.45.0.2/24","10.45.0.3/24","10.45.0.4/24")):
            link(name,"lab45",addr)
        for name,addr,port in (("gateway","10.45.0.3",4004),("gateway","10.45.0.3",443),
                               ("diag","10.45.0.2",4004)):
            p=subprocess.Popen(ns(name,sys.executable,"-u","-c",SERVER,addr,str(port)),stdout=subprocess.PIPE,text=True)
            servers.append(p)
            import select
            if not select.select([p.stdout],[],[],5)[0] or p.stdout.readline().strip()!="ready":
                raise RuntimeError("listener failed")
        cases=[("diag","10.45.0.3",4004,True),("diag","10.45.0.3",443,False),
               ("stranger","10.45.0.3",4004,False),("gateway","10.45.0.2",4004,False)]
        for a,b,c,_ in cases:
            probe(a,b,c,True)
        # Static neighbor entries avoid broad ARP permission in this lab.
        for a,b,addr in (("diag","gateway","10.45.0.3"),("gateway","diag","10.45.0.2"),
                         ("stranger","gateway","10.45.0.3")):
            mac=json.loads(run("ip","-n",b,"-j","link","show","dev",b+"p",capture_output=True).stdout)[0]["address"]
            ip("-n",a,"neigh","replace",addr,"lladdr",mac,"nud","permanent","dev",a+"p")
        policy="""table bridge ops45_lab {
 chain forward {
  type filter hook forward priority -300; policy accept;
  iifname "diagh" oifname "gatewayh" ip saddr 10.45.0.2 ip daddr 10.45.0.3 tcp dport 4004 ct state {new, established} accept
  iifname "gatewayh" oifname "diagh" ip saddr 10.45.0.3 ip daddr 10.45.0.2 tcp sport 4004 ct state established accept
  meta ibrname "lab45" drop
  meta obrname "lab45" drop
 }
}
"""
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"lab.nft";p.write_text(policy)
            run("nft","-c","-f",str(p));run("nft","-f",str(p))
            for case in cases:
                probe(*case)
        print("PASS OPS45 synthetic private TCP boundary",flush=True)
    finally:
        for p in servers:
            p.terminate();p.wait(timeout=5)
        for name in names:
            subprocess.run(["ip","netns","delete",name],capture_output=True)

if __name__=="__main__":
    main()
