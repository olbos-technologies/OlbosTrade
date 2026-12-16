"""Disposable-only policy and watchdog executables. No broker launcher."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import time
from ibkr_guard import fingerprint
from ibkr_ops46_supervisor import install_policy

def require_lab():
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise RuntimeError("disposable hosted runner required")
    if os.readlink("/proc/self/ns/net")==os.readlink("/proc/1/ns/net"):
        raise RuntimeError("private network namespace required")
    links=json.loads(subprocess.check_output(["ip","-j","link"],text=True,timeout=5))
    if {x["ifname"] for x in links}!={"lo"}:
        raise RuntimeError("unexpected lab interfaces")

def nft(*args, **kw):
    return subprocess.run(["nft",*args],check=True,text=True,timeout=5,**kw)

def actual_hash():
    return fingerprint(json.loads(nft("-j","list","table","inet","ops46_service_lab",capture_output=True).stdout))

def notify(message):
    addr=os.environ["NOTIFY_SOCKET"]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
        sock.connect("\0"+addr[1:] if addr.startswith("@") else addr)
        sock.sendall(message.encode())

def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("mode",choices=("policy","guard","runtime"))
    a.add_argument("--policy",type=Path)
    a.add_argument("--digest",required=True)
    args=a.parse_args()
    require_lab()
    if args.mode=="policy":
        if args.policy is None:raise ValueError("policy required")
        install_policy(args.policy,args.digest,lambda s:nft("-c","-f","-",input=s),lambda s:nft("-f","-",input=s))
        print(actual_hash(),flush=True)
    elif args.mode=="runtime":
        # Synthetic runtime only; no dockerd or broker launched by this unit.
        if actual_hash()!=args.digest:raise RuntimeError("initial firewall mismatch")
        notify("READY=1")
        while True:
            if actual_hash()!=args.digest:raise RuntimeError("firewall drift")
            time.sleep(.25)
    else:
        if actual_hash()!=args.digest:raise RuntimeError("initial firewall mismatch")
        notify("READY=1")
        while True:
            if actual_hash()!=args.digest:raise RuntimeError("firewall drift")
            notify("WATCHDOG=1")
            time.sleep(.25)
if __name__=="__main__":main()
