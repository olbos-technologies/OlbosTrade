"""Run locally built fixture through actual guest reboots."""
import json
from pathlib import Path
import subprocess
import sys
import os
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ibkr_ops46_vm_harness import verify

def main():
    if os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise RuntimeError("disposable hosted runner only")
    p=Path(sys.argv[1]).resolve(strict=True)
    subprocess.run(["sha256sum","-c",str(p/"fixture.sha256")],check=True)
    log=p/"serial.log"
    with log.open("w") as f:
        result=subprocess.run(["qemu-system-x86_64","-machine","q35,accel=tcg","-m","1536","-smp","2","-nic","none","-display","none","-monitor","none","-serial","stdio","-kernel",str(p/"vmlinuz"),"-initrd",str(p/"initrd"),"-append","root=/dev/vda rw console=ttyS0 ops46_guest=1","-drive",f"file={p/'guest.raw'},format=raw,if=virtio"],stdout=f,stderr=subprocess.STDOUT,timeout=600)
    result.check_returncode()
    records=[json.loads(line.split("OPS46_EVIDENCE ",1)[1]) for line in log.read_text(errors="replace").splitlines() if line.startswith("OPS46_EVIDENCE ")]
    verify(records)
    for key in ("policy_sha256","firewall_sha256"):
        assert records[0][key]==records[1][key], "restored policy mismatch"
    print(json.dumps(records,indent=2),flush=True)
    print("PASS actual isolated guest reboot and invalid-policy startup rejection",flush=True)
if __name__=="__main__":main()
