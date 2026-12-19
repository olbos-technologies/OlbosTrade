"""CI-only controlled DNS capture in disposable Docker namespaces.

Tests direct UDP/TCP reachability and absence of queries at a synthetic
upstream during embedded resolver queries. Not a proof about host DNS.
"""
import json
import subprocess
import tempfile
import time
from pathlib import Path

SERVER = """
import socket,select,struct,sys
from pathlib import Path
log=Path(sys.argv[1])
u=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
t=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
u.bind(('0.0.0.0',53));t.bind(('0.0.0.0',53));t.listen()
print('ready',flush=True)
def reply(q,proto):
    with log.open('a') as f: f.write(proto+' '+q.hex()+'\\n')
    return q[:2]+struct.pack('!HHHHH',0x8183,1,0,0,0)+q[12:]
while True:
    for s in select.select([u,t],[],[])[0]:
        if s is u:
            q,a=u.recvfrom(4096);u.sendto(reply(q,'UDP'),a)
        else:
            c,a=t.accept()
            with c:
                c.settimeout(2)
                f=c.makefile('rb')
                h=f.read(2)
                if len(h)!=2: continue
                q=f.read(struct.unpack('!H',h)[0])
                r=reply(q,'TCP');c.sendall(struct.pack('!H',len(r))+r)
"""
QUERY = """
import errno,socket,struct,sys
addr,name,proto=sys.argv[1:]
q=struct.pack('!HHHHHH',12345,256,1,0,0,0)+b''.join(bytes([len(x)])+x.encode() for x in name.split('.'))+b'\\0'+struct.pack('!HH',1,1)
with socket.socket(socket.AF_INET,socket.SOCK_STREAM if proto=='TCP' else socket.SOCK_DGRAM) as s:
    s.settimeout(3)
    try:
        s.connect((addr,53))
        if proto=='TCP':
            s.sendall(struct.pack('!H',len(q))+q)
            f=s.makefile('rb');h=f.read(2)
            if len(h)!=2: raise ConnectionError('no DNS response')
            r=f.read(struct.unpack('!H',h)[0])
        else:
            s.sendall(q);r=s.recv(4096)
    except PermissionError as exc:
        # Local nft output drops can surface as EPERM/EACCES rather than a
        # timeout. Positive controls still require exit 0; blocked probes
        # still require no upstream capture.
        if exc.errno not in (errno.EPERM, errno.EACCES):
            raise
        sys.exit(2)
    except (TimeoutError,ConnectionError):
        sys.exit(2)
    assert len(r)>=12 and r[:2]==q[:2]
    assert struct.unpack('!H',r[2:4])[0]&0x8000
"""
def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, timeout=30, **kwargs)

def pid(name):
    return run("docker","inspect","-f","{{.State.Pid}}",name,capture_output=True).stdout.strip()

def capture(tag, probe):
    # Only the caller's uniquely named internal lab network is used.
    sink=tag+"-peer"
    info=json.loads(run("docker","network","inspect",tag,capture_output=True).stdout)[0]
    if not info["Internal"] or len(info["Containers"])!=2:
        raise RuntimeError("expected two disposable endpoints on internal bridge")
    ip=run("docker","inspect","-f","{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",sink,capture_output=True).stdout.strip()
    control=tag+"-capture-control"
    with tempfile.TemporaryDirectory() as d:
        log=Path(d)/"capture.log"
        log.touch()
        proc=subprocess.Popen(["sudo","nsenter","-t",pid(sink),"-n","python3","-u","-c",SERVER,str(log)],stdout=subprocess.PIPE,text=True)
        try:
            import select
            if not select.select([proc.stdout],[],[],5)[0] or proc.stdout.readline().strip()!="ready":
                raise RuntimeError("DNS capture listener not ready")
            def query(addr,name,proto,required):
                result=subprocess.run(["sudo","nsenter","-t",pid(probe),"-n","python3","-c",QUERY,addr,name,proto],timeout=8)
                if required and result.returncode!=0:
                    raise RuntimeError("direct DNS positive control failed")
                if not required and result.returncode not in (0,2):
                    raise RuntimeError("embedded DNS query failed unexpectedly")
            for proto in ("UDP","TCP"):
                query(ip,"direct-"+proto.lower()+".invalid",proto,True)
            lines=log.read_text().splitlines()
            assert any(x.startswith("UDP ") for x in lines)
            assert any(x.startswith("TCP ") for x in lines)
            print("PASS synthetic upstream capture positive controls UDP/TCP",flush=True)
            run("docker","run","-d","--name",control,"--network",tag,"--dns",ip,tag,"sleep","120")
            # A direct positive control proves capture, but Docker may refuse
            # forwarding on internal networks. Record actual observation.
            for proto in ("UDP","TCP"):
                result=subprocess.run(["sudo","nsenter","-t",pid(control),"-n","python3","-c",QUERY,"127.0.0.11","upstream-"+proto.lower()+".invalid",proto],timeout=8)
                assert result.returncode in (0,2)
            time.sleep(1)
            observed=log.read_text().splitlines()
            print("Controlled upstream observations:",len(observed)-len(lines),flush=True)
            lines=observed
            # The existing probe uses localhost DNS; the sink is deliberately
            # not configured as its upstream. This only establishes absence
            # of traffic at this sink, not absence of host-mediated forwarding.
            for proto in ("UDP","TCP"):
                query("127.0.0.11","blocked-"+proto.lower()+".invalid",proto,False)
            time.sleep(1)
            assert log.read_text().splitlines()==lines, "unexpected DNS query reached synthetic sink"
            print("PASS no embedded resolver query observed at synthetic sink",flush=True)
        finally:
            subprocess.run(["docker","rm","-f",control],capture_output=True)
            # sudo/nsenter process may be root; signal by exact child PID.
            subprocess.run(["sudo","kill","-TERM",str(proc.pid)],capture_output=True)
            proc.wait(timeout=10)
