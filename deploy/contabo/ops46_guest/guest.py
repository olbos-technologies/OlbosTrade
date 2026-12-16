"""Synthetic guest only, never a production launcher."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

ROOT=Path("/var/lib/ops46-reboot")
POLICY=ROOT/"policy.nft"
APPROVED=Path("/usr/local/share/ops46-policy.sha256")
BOOT=Path("/proc/sys/kernel/random/boot_id")
TABLE="ops46_reboot"
def require_guest():
    if os.geteuid()!=0 or "ops46_guest=1" not in Path("/proc/cmdline").read_text().split():
        raise RuntimeError("dedicated guest required")
    if {p.name for p in Path("/sys/class/net").iterdir()}!={"lo"}:
        raise RuntimeError("external guest NIC")
def run(*args,check=True,**kw):
    return subprocess.run(args,check=check,text=True,capture_output=True,timeout=25,**kw)
def digest(data):
    return hashlib.sha256(data).hexdigest()
def normalized():
    data=json.loads(run("nft","-j","list","table","inet",TABLE).stdout)
    def clean(x):
        if isinstance(x,dict):return {k:clean(v) for k,v in x.items() if k not in ("handle","packets","bytes")}
        if isinstance(x,list):return [clean(v) for v in x]
        return x
    return digest(json.dumps(clean(data),sort_keys=True).encode())
def install():
    data=POLICY.read_bytes()
    if digest(data)!=APPROVED.read_text().strip():raise RuntimeError("policy digest rejected")
    run("nft","-c","-f","-",input=data.decode())
    run("nft","-f","-",input=data.decode())
    Path("/run/ops46-firewall").write_text(normalized())
def notify(msg):
    addr=os.environ["NOTIFY_SOCKET"]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as s:
        s.connect("\0"+addr[1:] if addr.startswith("@") else addr)
        s.sendall(msg.encode())
def guard():
    expected=Path("/run/ops46-firewall").read_text()
    if normalized()!=expected:raise RuntimeError("initial firewall mismatch")
    notify("READY=1")
    while True:
        if normalized()!=expected:raise RuntimeError("firewall drift")
        notify("WATCHDOG=1")
        time.sleep(.25)
def packets(protected):
    listeners=[]
    hits={4004:0,4005:0}
    stop=threading.Event()
    def serve(s,port):
        while not stop.is_set():
            try:
                c,_=s.accept()
                with c:
                    hits[port]+=1
                    c.sendall(b"ok")
            except TimeoutError:pass
    threads=[]
    try:
        for port in hits:
            s=socket.socket()
            s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            s.bind(("127.0.0.1",port));s.listen();s.settimeout(.2)
            listeners.append(s)
            t=threading.Thread(target=serve,args=(s,port),daemon=True)
            t.start();threads.append(t)
        def query(port):
            try:
                with socket.create_connection(("127.0.0.1",port),timeout=2) as c:
                    c.settimeout(2)
                    return c.recv(2)==b"ok"
            except TimeoutError:return False
        assert query(4004), "authorized positive control failed"
        assert query(4005) is (not protected), "wrong-port control failed"
        assert hits[4004]==1 and hits[4005]==(0 if protected else 1)
        if protected:
            rules=json.loads(run("nft","-j","list","table","inet",TABLE).stdout)["nftables"]
            counters=[e["counter"]["packets"] for entry in rules for e in entry.get("rule",{}).get("expr",[]) if "counter" in e]
            assert len(counters)==1 and counters[0]>0,"no actual drop counter"
    finally:
        stop.set()
        for t in threads:t.join(timeout=2)
        for s in listeners:s.close()
def workload():
    assert normalized()==Path("/run/ops46-firewall").read_text()
    Path("/run/ops46-workload-started").write_text(BOOT.read_text())
    packets(True)
def emit(record):
    with open("/dev/ttyS0","w") as serial:
        serial.write("OPS46_EVIDENCE "+json.dumps(record,sort_keys=True)+"\n")
        serial.flush()
def driver():
    phasefile=ROOT/"phase"
    phase=int(phasefile.read_text())
    assert phase in (0,1,2)
    boot=BOOT.read_text().strip()
    assert not run("ip","-4","route","show","default").stdout.strip()
    assert not run("ip","-6","route","show","default").stdout.strip()
    run("ip","link","set","lo","up")
    assert run("nft","list","table","inet",TABLE,check=False).returncode!=0
    assert not Path("/run/ops46-workload-started").exists()
    packets(False)
    result=run("systemctl","start","ops46-guest-workload.service",check=False)
    record=dict(phase=("before","after","invalid-policy")[phase],boot_id=boot,no_external_nic=True)
    if phase<2:
        assert result.returncode==0,result.stderr
        assert Path("/run/ops46-workload-started").read_text().strip()==boot
        assert run("systemctl","is-active","ops46-guest-policy.service").stdout.strip()=="active"
        assert run("systemctl","is-active","ops46-guest-guard.service").stdout.strip()=="active"
        assert normalized()==Path("/run/ops46-firewall").read_text()
        record.update(policy_verified=True,guard_ready=True,allowed_tcp=True,denied_tcp=True,workload_started=True,policy_sha256=digest(POLICY.read_bytes()),firewall_sha256=normalized())
        if phase==0:
            (ROOT/"first-boot").write_text(boot)
        else:
            assert (ROOT/"first-boot").read_text()!=boot
            POLICY.write_bytes(POLICY.read_bytes()+b"\n# deliberately altered\n")
        phasefile.write_text(str(phase+1))
    else:
        assert result.returncode!=0
        assert not Path("/run/ops46-workload-started").exists()
        assert run("systemctl","is-failed","ops46-guest-policy.service",check=False).returncode==0
        assert run("nft","list","table","inet",TABLE,check=False).returncode!=0
        assert digest(POLICY.read_bytes())!=APPROVED.read_text().strip()
        record.update(workload_started=False,policy_rejected=True)
    emit(record)
    os.sync()
    run("systemctl","--no-block","reboot" if phase<2 else "poweroff")
if __name__=="__main__":
    require_guest()
    {"policy":install,"guard":guard,"workload":workload,"driver":driver}[sys.argv[1]]()
