#!/usr/bin/env python3
"""Synthetic packet lab. Must execute inside an isolated outer net namespace.

No Docker, real broker, DNS queries or external interfaces. Fail, never skip,
if the kernel lacks the required support.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ibkr_egress import render
from ibkr_namespace_policy import render as render_namespace
from ibkr_ops46_endpoint import render as render_endpoint
from ibkr_guard import fingerprint, TABLES

def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)

def ip(*args):
    run("ip", *args)

def ns(name, *args):
    return ("ip", "netns", "exec", name, *args)

def link(name, bridge, addr):
    ip("netns", "add", name)
    ip("link", "add", name+"h", "type", "veth", "peer", "name", name+"p")
    ip("link", "set", name+"h", "master", bridge)
    ip("link", "set", name+"h", "up")
    ip("link", "set", name+"p", "netns", name)
    ip("-n", name, "link", "set", name+"p", "up")
    ip("-n", name, "link", "set", "lo", "up")
    ip("-n", name, "addr", "add", addr, "dev", name+"p")

SERVER = "import socket,sys;s=socket.socket(socket.AF_INET6 if ':' in sys.argv[1] else socket.AF_INET);s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind((sys.argv[1],int(sys.argv[2])));s.listen();print('ready',flush=True)\nwhile True:\n c,a=s.accept();c.sendall(b'LAB');c.close()"
CLIENT = "import socket,sys;s=socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=3);assert s.recv(3)==b'LAB'"

def probe(source, addr, port, allowed):
    cmd = (sys.executable, "-c", CLIENT, addr, str(port))
    result = subprocess.run(ns(source,*cmd) if source else cmd,
                            capture_output=True, timeout=6)
    if (result.returncode == 0) != allowed:
        raise AssertionError((source,addr,port,allowed,result.stderr))
    print("PASS", source or "router", addr, port, "allowed" if allowed else "denied", flush=True)

def udp_probe(source, addr, port, allowed):
    # Synthetic payload, not a DNS query. Socket timeout is a negative
    # control only after observing the same listener's positive response.
    client = "import socket,sys;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.settimeout(2);s.sendto(b'LAB',(sys.argv[1],int(sys.argv[2])));assert s.recv(3)==b'LAB'"
    result = subprocess.run(ns(source,sys.executable,"-c",client,addr,str(port)),
                            capture_output=True,timeout=4)
    if (result.returncode == 0) != allowed:
        raise AssertionError((source,addr,port,allowed,result.stderr))
    print("PASS UDP",source,addr,port,"allowed" if allowed else "denied",flush=True)


def main():
    # The caller must unshare before any mutation. Refuse if any real NIC
    # exists, or if still in the initial PID namespace's network namespace.
    if os.geteuid() != 0 or os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise RuntimeError("requires separate outer network namespace")
    import json
    links = json.loads(run("ip", "-j", "link", capture_output=True).stdout)
    if {link["ifname"] for link in links} != {"lo"}:
        raise RuntimeError("outer namespace is not empty")
    # sysfs may reflect the original mount namespace; ip queries netlink.
    if run("ip", "route", "show", "default", capture_output=True).stdout.strip():
        raise RuntimeError("unexpected default route")
    servers = []
    names = ("gw","peer","remote","broker","other","stranger")
    try:
        ip("link","set","lo","up")
        for bridge, addr in (("olbosibkr1","10.91.1.1/24"),("olbosibkr0","10.91.2.1/24"),
                             ("labwan","8.8.8.1/24"),("labother","10.91.3.1/24")):
            ip("link","add",bridge,"type","bridge")
            ip("addr","add",addr,"dev",bridge)
            ip("link","set",bridge,"up")
        for name, bridge, addr, gateway in (
            ("gw","olbosibkr1","10.91.1.2/24","10.91.1.1"),
            ("peer","olbosibkr1","10.91.1.3/24","10.91.1.1"),
            ("remote","labwan","8.8.8.8/24","8.8.8.1"),
            ("broker","olbosibkr0","10.91.2.2/24","10.91.2.1"),
            ("other","labother","10.91.3.2/24","10.91.3.1")):
            link(name,bridge,addr)
            ip("-n",name,"route","add","default","via",gateway)
        run("sysctl","-w","net.ipv4.ip_forward=1","net.ipv6.conf.all.forwarding=1")
        for dev,addr in (("olbosibkr1","fd91:1::1/64"),("labwan","fd91:2::1/64")):
            ip("-6","addr","add",addr,"dev",dev,"nodad")
        for name,addr,via in (("gw","fd91:1::2/64","fd91:1::1"),("remote","fd91:2::2/64","fd91:2::1")):
            ip("-n",name,"-6","addr","add",addr,"dev",name+"p","nodad")
            ip("-n",name,"-6","route","add","default","via",via)
        # Pin synthetic neighbors to avoid IPv6 NDP timing and multicast
        # behavior of disposable bridges; routing and packet filtering still
        # must pass the same TCP positive and negative controls.
        for name, bridge, endpoint, router in (
            ("gw", "olbosibkr1", "fd91:1::2", "fd91:1::1"),
            ("remote", "labwan", "fd91:2::2", "fd91:2::1"),
        ):
            endpoint_mac = json.loads(run("ip", "-n", name, "-j", "link", "show", "dev", name+"p", capture_output=True).stdout)[0]["address"]
            bridge_mac = json.loads(run("ip", "-j", "link", "show", "dev", bridge, capture_output=True).stdout)[0]["address"]
            ip("-6", "neigh", "replace", endpoint, "lladdr", endpoint_mac, "nud", "permanent", "dev", bridge)
            ip("-n", name, "-6", "neigh", "replace", router, "lladdr", bridge_mac, "nud", "permanent", "dev", name+"p")
            ip("link", "set", bridge, "type", "bridge", "mcast_snooping", "0")
        def server(name,addr,port):
            cmd=(sys.executable,"-u","-c",SERVER,addr,str(port))
            proc=subprocess.Popen(ns(name,*cmd) if name else cmd,stdout=subprocess.PIPE,text=True)
            servers.append(proc)
            import select
            if not select.select([proc.stdout],[],[],5)[0] or proc.stdout.readline().strip()!="ready":
                raise RuntimeError("lab listener failed")
        for name,addr,port in (("remote","8.8.8.8",4000),("remote","8.8.8.8",443),
                               ("remote","8.8.8.8",53),("peer","10.91.1.3",4000),
                               ("broker","10.91.2.2",4000),("gw","10.91.1.2",4000),
                               ("remote","fd91:2::2",4000),(None,"10.91.1.1",4000)):
            server(name,addr,port)
        cases=[("gw","8.8.8.8",4000,True),("gw","8.8.8.8",443,False),
               ("gw","8.8.8.8",53,False),("gw","10.91.1.3",4000,False),
               ("gw","10.91.2.2",4000,False),("gw","10.91.1.1",4000,False),
               ("remote","10.91.1.2",4000,False),(None,"10.91.1.2",4000,False),
               ("gw","fd91:2::2",4000,False),("other","8.8.8.8",443,True)]
        # Positive controls: every endpoint works before installing policy.
        for source,addr,port,_ in cases:
            probe(source,addr,port,True)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"policy.nft"
            path.write_text(render([{"hostname":"ndc1.ibllc.com","ipv4":"8.8.8.8"}]))
            run("nft","-c","-f",str(path))
            run("nft","-f",str(path))
            for case in cases:
                probe(*case)
            def hashes():
                return {family+"/"+table: fingerprint(json.loads(run("nft","-j","list","table",family,table,capture_output=True).stdout)) for family,table in TABLES}
            baseline = hashes()
            # Actual kernel rules, not a mocked fingerprint. Tamper only in
            # the isolated namespace; no production firewall mutation.
            run("nft","add","rule","inet","olbos_ibkr_guard","forward_guard","counter","drop")
            assert hashes() != baseline, "tampering not detected"
            print("PASS actual firewall tamper fingerprint",flush=True)
            # Atomically replace both owned tables from saved policy. This is
            # a reload rehearsal, NOT host reboot or daemon persistence.
            saved = path.read_text()
            path.write_text("delete table inet olbos_ibkr_guard\ndelete table bridge olbos_ibkr_l2\n"+saved)
            run("nft","-c","-f",str(path))
            run("nft","-f",str(path))
            assert hashes() == baseline, "reload did not restore approved rules"
            probe("gw","8.8.8.8",4000,True)
            probe("gw","8.8.8.8",443,False)
            probe("gw","fd91:2::2",4000,False)
            print("PASS atomic firewall reload and packet controls",flush=True)
            run("nft","list","table","inet","olbos_ibkr_guard")
            run("nft","list","table","bridge","olbos_ibkr_l2")
            run("nft","delete","table","inet","olbos_ibkr_guard")
            run("nft","delete","table","bridge","olbos_ibkr_l2")
            path.write_text(render([]))
            run("nft","-f",str(path))
            probe("gw","8.8.8.8",4000,False)
            probe("other","8.8.8.8",443,True)
            # Independent boundary: remove BOTH host tables in the isolated
            # lab, then install only the gateway namespace policy. No gateway
            # image, external NIC, real DNS or brokerage traffic.
            run("nft","delete","table","inet","olbos_ibkr_guard")
            run("nft","delete","table","bridge","olbos_ibkr_l2")
            server("gw","127.0.0.11",5353)
            server("gw","127.0.0.1",4004)
            udp_server = "import socket,sys;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.bind((sys.argv[1],int(sys.argv[2])));print('ready',flush=True)\nwhile True:\n data,addr=s.recvfrom(64);s.sendto(data,addr)"
            import select
            udp_cases = [("127.0.0.11",5354,False),("127.0.0.1",53,False),("127.0.0.1",5354,True)]
            for addr, port, _ in udp_cases:
                proc = subprocess.Popen(ns("gw",sys.executable,"-u","-c",udp_server,addr,str(port)),stdout=subprocess.PIPE,text=True)
                servers.append(proc)
                if not select.select([proc.stdout],[],[],5)[0] or proc.stdout.readline().strip()!="ready":
                    raise RuntimeError("UDP lab listener failed")
                udp_probe("gw",addr,port,True)
            probe("gw","127.0.0.11",5353,True)
            probe("gw","127.0.0.1",4004,True)
            probe("gw","8.8.8.8",443,True)
            probe("remote","10.91.1.2",4000,True)
            policy = render_namespace([{"hostname":"ndc1.ibllc.com","ipv4":"8.8.8.8"}])
            run(*ns("gw","nft","-c","-f","-"),input=policy)
            run(*ns("gw","nft","-f","-"),input=policy)
            for case in cases:
                probe(*case)
            probe("gw","127.0.0.11",5353,False)
            for addr, port, allowed in udp_cases:
                udp_probe("gw",addr,port,allowed)
            probe("gw","127.0.0.1",4004,True)
            # Empty allowlist must stop the previously allowed tuple.
            run(*ns("gw","nft","-f","-"),input="delete table inet olbos_ibkr_namespace\n"+render_namespace([]))
            probe("gw","8.8.8.8",4000,False)
            probe("other","8.8.8.8",443,True)
            print("PASS independent namespace policy without host guard",flush=True)
            # Related ICMP from the synthetic router, not from the approved
            # destination itself. Read the real rule counter, not just the
            # client's timeout, to prove the error arrived and was accepted.
            server("remote","8.8.8.8",4001)
            records = [{"hostname":"ndc1.ibllc.com","ipv4":"8.8.8.8"}]
            def replace_namespace(records, **kwargs):
                run(*ns("gw","nft","-f","-"),input="delete table inet olbos_ibkr_namespace\n"+render_namespace(records,**kwargs))
            replace_namespace(records)
            probe("gw","8.8.8.8",4001,True)
            run("nft","-f","-",input="""table inet ops48_icmp_lab {
                chain forward { type filter hook forward priority -5; policy accept;
                    ip saddr 10.91.1.2 ip daddr 8.8.8.8 tcp dport 4001 reject with icmp type admin-prohibited
                }
            }""")
            def icmp_hits():
                data=json.loads(run(*ns("gw","nft","-j","list","table","inet","olbos_ibkr_namespace"),capture_output=True).stdout)
                rules=[e["rule"]["expr"] for e in data["nftables"] if "rule" in e and "related" in json.dumps(e["rule"])]
                assert len(rules)==1, "missing related ICMP rule"
                return next(e["counter"]["packets"] for e in rules[0] if "counter" in e)
            before=icmp_hits()
            probe("gw","8.8.8.8",4001,False)
            assert icmp_hits()>before, "related ICMP never reached allow rule"
            replace_namespace([])
            before=icmp_hits()
            probe("gw","8.8.8.8",4001,False)
            assert icmp_hits()==before, "empty allowlist permitted related ICMP"
            run("nft","delete","table","inet","ops48_icmp_lab")
            replace_namespace(records)
            probe("gw","8.8.8.8",4001,True)
            print("PASS related ICMP original tuple enforcement",flush=True)

            # A second, isolated API interface; the synthetic veth/MAC/IP
            # inventory is bound to the existing endpoint renderer. This is
            # not a production Docker identity or a vendor API connection.
            ip("link","add","gwbrokerh","type","veth","peer","name","gwbrokerp")
            ip("link","set","gwbrokerh","master","olbosibkr0")
            ip("link","set","gwbrokerh","up")
            ip("link","set","gwbrokerp","netns","gw")
            ip("-n","gw","link","set","gwbrokerp","up")
            ip("-n","gw","addr","add","10.91.2.3/24","dev","gwbrokerp")
            link("stranger","olbosibkr0","10.91.2.4/24")
            def mac(name,dev):
                return json.loads(run("ip","-n",name,"-j","link","show","dev",dev,capture_output=True).stdout)[0]["address"]
            a,b=mac("broker","brokerp"),mac("gw","gwbrokerp")
            ip("-n","broker","neigh","replace","10.91.2.3","lladdr",b,"nud","permanent","dev","brokerp")
            ip("-n","gw","neigh","replace","10.91.2.2","lladdr",a,"nud","permanent","dev","gwbrokerp")
            expected={"diag":dict(id="a"*64,network="b"*64,endpoint="c"*64,veth="brokerh",mac=a,ip="10.91.2.2"),
                      "gateway":dict(id="d"*64,network="b"*64,endpoint="e"*64,veth="gwbrokerh",mac=b,ip="10.91.2.3")}
            run(*ns("gw","nft","delete","table","inet","olbos_ibkr_namespace"))
            server("gw","10.91.2.3",4004)
            server("gw","10.91.2.3",4005)
            server("broker","10.91.2.2",4004)
            api_cases=[("broker","10.91.2.3",4004,True),("broker","10.91.2.3",4005,False),
                       ("stranger","10.91.2.3",4004,False),("gw","10.91.2.2",4004,False)]
            for source,addr,port,_ in api_cases:
                probe(source,addr,port,True)
            api_policy=render_namespace(records,expected=expected,actual=expected,interface="gwbrokerp")
            run(*ns("gw","nft","-c","-f","-"),input=api_policy)
            run(*ns("gw","nft","-f","-"),input=api_policy)
            host_policy=render_endpoint(expected,expected,"olbosibkr0")
            run("nft","-c","-f","-",input=host_policy)
            run("nft","-f","-",input=host_policy)
            for case in api_cases:
                probe(*case)
            probe("gw","8.8.8.8",4000,True)
            probe("gw","8.8.8.8",443,False)
            # Removing the optional namespace API contract closes the path
            # even while the exact host bridge contract is still installed.
            replace_namespace(records)
            probe("broker","10.91.2.3",4004,False)
            print("PASS exact diagnostic API path",flush=True)
    finally:
        for proc in servers:
            proc.terminate()
            proc.wait(timeout=5)
        for name in names:
            subprocess.run(["ip","netns","delete",name],capture_output=True)

if __name__=="__main__":
    main()
