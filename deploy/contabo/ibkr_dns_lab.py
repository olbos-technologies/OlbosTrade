#!/usr/bin/env python3
"""CI-only Docker DNS lab, using host Python via a local static busybox image.

No gateway, broker credentials, public DNS query, image pull or server access.
"""
import os
import json
import time
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

def run(*args, **kw):
    return subprocess.run(args, check=True, text=True, timeout=60, **kw)

def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("GitHub-hosted disposable runner only")
    tag = "olbos-dns-lab-"+uuid.uuid4().hex[:10]
    names = [tag+"-peer", tag+"-probe"]
    bb = shutil.which("busybox")
    if not bb:
        raise RuntimeError("busybox-static required")
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)
        shutil.copyfile(bb,p/"busybox")
        (p/"busybox").chmod(0o755)
        (p/"Dockerfile").write_text('FROM scratch\nCOPY busybox /busybox\nENTRYPOINT ["/busybox"]\n')
        try:
            run("docker","build","--network","none","-t",tag,d)
            run("docker","network","create","--internal",tag)
            for name in names:
                run("docker","run","-d","--name",name,"--network",tag,
                    "--dns","127.0.0.1","--restart","no",tag,"sleep","300")
            pid=run("docker","inspect","-f","{{.State.Pid}}",names[1],capture_output=True).stdout.strip()
            # Host Python enters only the probe's network namespace. Query
            # the embedded resolver directly, with no libc search domains.
            # .invalid is reserved; the internal bridge has no external route.
            code = """
import socket,struct,sys
def query(name,tcp):
    q=struct.pack('!HHHHHH',12345,256,1,0,0,0)+b''.join(bytes([len(x)])+x.encode() for x in name.split('.'))+b'\\0'+struct.pack('!HH',1,1)
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as s:
        s.settimeout(5)
        s.connect(('127.0.0.11',53))
        if tcp:
            s.sendall(struct.pack('!H',len(q))+q)
            f=s.makefile('rb'); size=struct.unpack('!H',f.read(2))[0]; data=f.read(size)
        else:
            s.sendall(q); data=s.recv(4096)
    ident,flags,qd,an,ns,ar=struct.unpack('!HHHHHH',data[:12])
    assert ident==12345 and flags&32768
    return flags&15,an
for tcp in (False,True):
    rc,an=query(sys.argv[1],tcp)
    assert rc==0 and an>0, (tcp,rc,an)
    print('PASS embedded DNS local-name positive control', 'TCP' if tcp else 'UDP',flush=True)
    try:
        rc,an=query('olbos-probe.invalid',tcp)
    except (TimeoutError,ConnectionError):
        print('PASS unknown-name no response',tcp,flush=True)
    else:
        assert rc in (2,3,5) and an==0,(tcp,rc,an)
        print('PASS unknown-name rejected',tcp,flush=True)
"""
            run("sudo","nsenter","-t",pid,"-n","python3","-c",code,names[0])
            # Recreate process within the same container; check resolver policy
            # survives a container restart. This is not a host reboot test.
            run("docker","restart",names[1])
            pid=run("docker","inspect","-f","{{.State.Pid}}",names[1],capture_output=True).stdout.strip()
            run("sudo","nsenter","-t",pid,"-n","python3","-c",code,names[0])
            # Capture actual queries at an explicitly configured synthetic
            # upstream. Use a separate internal-only network with no route
            # to public DNS. On an internal network Docker may refuse external
            # forwarding even with a configured upstream; require direct
            # positive controls instead of assuming forwarding occurred.
            from ibkr_dns_capture import capture
            capture(tag, names[1])
            # The real guard kill action is exercised on this disposable
            # container only. Missing baseline must reject before any startup.
            from ibkr_guard import verify_once
            cid = run("docker","inspect","-f","{{.Id}}",names[1],capture_output=True).stdout.strip()
            try:
                verify_once(cid, {})
            except RuntimeError as exc:
                assert "kill requested" in str(exc)
            else:
                raise AssertionError("guard accepted missing baseline")
            assert run("docker","inspect","-f","{{.State.Running}}",cid,capture_output=True).stdout.strip()=="false"
            assert run("docker","inspect","-f","{{.State.ExitCode}}",cid,capture_output=True).stdout.strip()=="137"
            time.sleep(1)
            assert run("docker","inspect","-f","{{.State.Running}}",cid,capture_output=True).stdout.strip()=="false"
            print("PASS actual guard termination and no automatic restart",flush=True)
            print("NOTE: negative answers do not establish absence of host-mediated forwarding")
        finally:
            for name in names:
                subprocess.run(["docker","rm","-f",name],capture_output=True)
            subprocess.run(["docker","network","rm",tag],capture_output=True)
            subprocess.run(["docker","image","rm",tag],capture_output=True)

if __name__=="__main__":
    main()
