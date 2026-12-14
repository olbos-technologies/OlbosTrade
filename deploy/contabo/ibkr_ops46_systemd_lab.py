"""Hosted CI only: actual systemd dependency and guard-death tests.

Uses unique transient units and synthetic sleep processes, no enabled units,
production service names, persistent host files, broker or server access.
"""
import os
import subprocess
import sys
import time
import uuid

def run(*args, check=True):
    return subprocess.run(args, text=True, capture_output=True, timeout=30, check=check)

def main():
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise RuntimeError("hosted disposable CI only")
    if open("/proc/1/comm").read().strip()!="systemd":
        raise RuntimeError("actual systemd required; no skip")
    prefix="olbos-ops46-"+uuid.uuid4().hex[:12]
    policy,guard,work=[prefix+"-"+name+".service" for name in ("policy","guard","work")]
    def state(unit):
        return run("systemctl","show","-p","ActiveState","--value",unit).stdout.strip()
    def pid(unit):
        return int(run("systemctl","show","-p","MainPID","--value",unit).stdout.strip())
    def transient(unit,props,*cmd,check=True):
        argv=["systemd-run","--quiet","--unit",unit]
        for prop in props: argv+=["--property",prop]
        return run(*argv,"--",*cmd,check=check)
    try:
        # A failing policy prerequisite cannot permit a dependent process.
        bad=transient(policy,["Type=oneshot","RemainAfterExit=yes"],"/usr/bin/false",check=False)
        assert bad.returncode!=0 or state(policy)=="failed"
        attempt=transient(work,["Type=exec","Requires="+policy,"After="+policy,"Restart=no"],"/usr/bin/sleep","60",check=False)
        assert attempt.returncode!=0 and pid(work)==0, "failed policy permitted workload"
        print("PASS systemd failed prerequisite blocks synthetic workload",flush=True)
        run("systemctl","stop",work,policy,check=False)
        run("systemctl","reset-failed",work,policy,check=False)
        # Unique second set avoids transient-unit garbage collection races.
        policy=prefix+"-policy-ok.service"
        work=prefix+"-work-ok.service"
        transient(policy,["Type=oneshot","RemainAfterExit=yes"],"/usr/bin/true")
        assert state(policy)=="active"
        # Real Type=notify handshake: systemd waits until READY=1.
        code="import os,socket,time;s=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM);a=os.environ['NOTIFY_SOCKET'];s.connect('\\0'+a[1:] if a.startswith('@') else a);s.sendall(b'READY=1');time.sleep(60)"
        transient(guard,["Type=notify","NotifyAccess=main","Requires="+policy,"After="+policy,"Restart=no","TimeoutStartSec=10"],sys.executable,"-c",code)
        assert state(guard)=="active" and pid(guard)>1
        transient(work,["Type=exec","BindsTo="+guard+" "+policy,"After="+guard+" "+policy,"Restart=no","KillMode=control-group"],"/usr/bin/sleep","60")
        assert state(work)=="active" and pid(work)>1
        target=pid(work)
        # Actual systemd dependency propagation after uncatchable guard death.
        run("systemctl","kill","--kill-who=main","--signal=SIGKILL",guard)
        for _ in range(100):
            if pid(work)==0 and state(work) in ("inactive","failed"): break
            time.sleep(.1)
        else: raise AssertionError("systemd did not contain workload")
        assert not os.path.exists("/proc/"+str(target)), "workload PID remains"
        print("PASS systemd guard readiness and SIGKILL dependency containment",flush=True)
    finally:
        for unit in (work,guard,policy,prefix+"-work.service",prefix+"-policy.service"):
            run("systemctl","stop",unit,check=False)
            run("systemctl","reset-failed",unit,check=False)
if __name__=="__main__":
    main()
