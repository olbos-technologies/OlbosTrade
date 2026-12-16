"""Disposable process supervision regression, never starts a broker or service.

The outer supervisor owns both child handles and keeps the workload stopped
until guard readiness. A dead guard is contained by the independent parent.
"""
import os
import select
import signal
import subprocess
import sys
import time

def main():
    if os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise RuntimeError("hosted disposable CI only")
    if os.readlink("/proc/self/ns/net")==os.readlink("/proc/1/ns/net"):
        raise RuntimeError("isolated network namespace required")
    for abrupt in (False,True):
        guard=None
        workload=None
        try:
            # Exact child PIDs, no process-name matching, no external process.
            guard=subprocess.Popen([sys.executable,"-u","-c",
                "import time; print('ready',flush=True); time.sleep(60)"],
                stdout=subprocess.PIPE,text=True)
            if not select.select([guard.stdout],[],[],5)[0] or guard.stdout.readline().strip()!="ready" or guard.poll() is not None:
                raise RuntimeError("guard failed readiness")
            workload=subprocess.Popen([sys.executable,"-u","-c","import time; print('ready',flush=True); time.sleep(60)"],
                stdout=subprocess.PIPE,text=True)
            if not select.select([workload.stdout],[],[],5)[0] or workload.stdout.readline().strip()!="ready":
                raise RuntimeError("workload failed positive control")
            assert guard.poll() is None and workload.poll() is None
            guard.send_signal(signal.SIGKILL if abrupt else signal.SIGTERM)
            code=guard.wait(timeout=5)
            assert code==-(signal.SIGKILL if abrupt else signal.SIGTERM)
            # Independent parent detects child exit, even on uncatchable kill.
            assert workload.poll() is None
            workload.kill()
            assert workload.wait(timeout=5)==-signal.SIGKILL
            print("PASS independent parent contains synthetic workload after guard", "SIGKILL" if abrupt else "SIGTERM",flush=True)
        finally:
            for child in (workload,guard):
                if child is not None and child.poll() is None:
                    child.kill();child.wait(timeout=5)
if __name__=="__main__":
    main()
