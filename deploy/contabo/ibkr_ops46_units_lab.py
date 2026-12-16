"""Exercise repository unit templates with real systemd on disposable CI only.

Unique runtime unit files, private named netns, no enabled services. The
locked workload template is never altered on disk in the repository.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from ibkr_guard import fingerprint
import json

def run(*args,check=True,**kw):
    return subprocess.run(args,check=check,text=True,capture_output=True,timeout=30,**kw)

def main():
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise RuntimeError("disposable hosted runner required")
    if Path("/proc/1/comm").read_text().strip()!="systemd":
        raise RuntimeError("systemd required")
    token="ops46-"+uuid.uuid4().hex[:12]
    names=("policy","daemon","guard","workload")
    unit=lambda role:token+"-"+role+".service"
    root=Path("/run/systemd/system")
    paths=[]
    def state(role):
        return run("systemctl","show","-p","ActiveState","--value",unit(role)).stdout.strip()
    def pid(role):
        return int(run("systemctl","show","-p","MainPID","--value",unit(role)).stdout.strip())
    with tempfile.TemporaryDirectory(prefix=token+"-") as d:
        folder=Path(d)
        source=Path(__file__).resolve().parent
        for name in ("ibkr_ops46_service.py","ibkr_ops46_supervisor.py","ibkr_ops46_endpoint.py","ibkr_guard.py","ibkr_egress.py"):
            shutil.copyfile(source/name,folder/name)
        policy=folder/"policy.nft"
        policy.write_text("table inet ops46_service_lab {\n chain output {\n  type filter hook output priority 0; policy accept;\n  tcp dport 4004 counter drop\n }\n}\n")
        policy.chmod(0o600)
        digest=hashlib.sha256(policy.read_bytes()).hexdigest()
        env=folder/"acceptance.env"
        def write_env(pd,fd):
            env.write_text("GITHUB_ACTIONS=true\nRUNNER_ENVIRONMENT=github-hosted\nPOLICY_DIGEST="+pd+"\nFIREWALL_DIGEST="+fd+"\n")
            env.chmod(0o600)
        write_env("0"*64,"0"*64)
        run("ip","netns","add",token)
        try:
            for role in names:
                text=(source/"ops46_lab_units"/("ops46-"+role+".service")).read_text()
                if role=="workload":
                    assert "ExecStart=/usr/bin/false" in text
                    # The production candidate remains locked; only the unique
                    # synthetic test unit receives a sleep process.
                    text=text.replace("ExecStart=/usr/bin/false","ExecStart=/usr/bin/sleep 60")
                text=text.replace("/opt/ops46-lab",str(folder)).replace("/run/netns/ops46-lab","/run/netns/"+token)
                for n in names:
                    text=text.replace("ops46-"+n+".service",unit(n))
                path=root/unit(role)
                if path.exists():raise RuntimeError("unit collision")
                path.write_text(text);paths.append(path)
            run("systemctl","daemon-reload")
            bad=run("systemctl","start",unit("workload"),check=False)
            assert bad.returncode!=0 and pid("workload")==0
            assert run("ip","netns","exec",token,"nft","list","table","inet","ops46_service_lab",check=False).returncode!=0
            for role in reversed(names):
                run("systemctl","stop",unit(role),check=False)
                run("systemctl","reset-failed",unit(role),check=False)
            write_env(digest,"0"*64)
            run("systemctl","start",unit("policy"))
            installed=json.loads(run("ip","netns","exec",token,"nft","-j","list","table","inet","ops46_service_lab").stdout)
            expected=fingerprint(installed)
            write_env(digest,expected)
            run("systemctl","start",unit("workload"))
            assert all(state(role)=="active" for role in names)
            target=pid("workload")
            assert target>1 and pid("guard")>1
            run("ip","netns","exec",token,"nft","add","rule","inet","ops46_service_lab","output","counter","drop")
            for _ in range(100):
                if pid("workload")==0 and state("workload") in ("inactive","failed"):break
                time.sleep(.1)
            else:raise AssertionError("workload survived firewall drift")
            assert not Path("/proc/"+str(target)).exists()
            print("PASS actual persistent unit templates and firewall-drift containment",flush=True)
        finally:
            for role in reversed(names):run("systemctl","stop",unit(role),check=False)
            for path in paths:path.unlink(missing_ok=True)
            run("systemctl","daemon-reload")
            run("ip","netns","delete",token)
if __name__=="__main__":main()
