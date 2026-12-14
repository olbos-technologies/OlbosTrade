"""Run actual policy and watchdog executables in a disposable namespace."""
import hashlib
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time
from ibkr_ops46_service import require_lab,actual_hash,nft

def main():
    require_lab()
    script=Path(__file__).with_name("ibkr_ops46_service.py")
    with tempfile.TemporaryDirectory() as d:
        p=Path(d);policy=p/"policy.nft"
        policy.write_text("table inet ops46_service_lab {\n chain output {\n  type filter hook output priority 0; policy accept;\n  tcp dport 4004 counter drop\n }\n}\n")
        policy.chmod(0o600)
        digest=hashlib.sha256(policy.read_bytes()).hexdigest()
        def install(digest):
            return subprocess.run([sys.executable,str(script),"policy","--policy",str(policy),"--digest",digest],capture_output=True,text=True,timeout=15)
        assert install("0"*64).returncode!=0
        assert subprocess.run(["nft","list","table","inet","ops46_service_lab"],capture_output=True).returncode!=0
        original=policy.read_bytes()
        policy.write_text("not a valid nftables ruleset\n")
        assert install(hashlib.sha256(policy.read_bytes()).hexdigest()).returncode!=0
        assert subprocess.run(["nft","list","table","inet","ops46_service_lab"],capture_output=True).returncode!=0
        policy.write_bytes(original)
        result=install(digest)
        assert result.returncode==0,result.stderr
        expected=actual_hash()
        assert result.stdout.strip()==expected
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as listener:
            address=str(p/"notify");listener.bind(address);listener.settimeout(5)
            env=dict(os.environ,NOTIFY_SOCKET=address)
            guard=subprocess.Popen([sys.executable,str(script),"guard","--digest",expected],env=env)
            try:
                assert listener.recv(128)==b"READY=1"
                assert listener.recv(128)==b"WATCHDOG=1"
                nft("add","rule","inet","ops46_service_lab","output","counter","drop")
                assert guard.wait(timeout=5)!=0
                print("PASS actual policy digest enforcement and independent guard drift exit",flush=True)
            finally:
                if guard.poll() is None:guard.kill();guard.wait(timeout=5)
if __name__=="__main__":main()
