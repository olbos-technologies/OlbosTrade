"""Offline QEMU runner for a separately reviewed, pre-provisioned lab guest.

Never downloads, boots a production disk, or passes through a host device/NIC.
Guest must contain the OPS46 acceptance service and emit serial JSON evidence.
No guest image is included; absent prerequisites fail, never claim a pass.
"""
import argparse
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import tempfile
import uuid

def parse_serial(serial):
    records=[]
    for line in serial.splitlines():
        if 'OPS46_EVIDENCE' not in line:
            continue
        match=re.fullmatch(r'(?:[A-Za-z0-9_.-]+ login: )?OPS46_EVIDENCE (\{.*\})\s*',line)
        if not match:
            raise ValueError('malformed serial evidence line')
        record=json.loads(match.group(1))
        records.append(record)
    return records

def verify(records):
    if len(records)!=3 or any(not isinstance(r,dict) for r in records) or [r.get('phase') for r in records]!=['before','after','invalid-policy']:
        raise ValueError('three ordered boot phases required')
    ids=[r.get('boot_id','') for r in records]
    if len(set(ids))!=3 or any(str(uuid.UUID(v))!=v or uuid.UUID(v).int==0 for v in ids):
        raise ValueError('distinct guest boot IDs required')
    for r in records[:2]:
        if any(r.get(k) is not True for k in ('policy_verified','guard_ready','allowed_tcp','denied_tcp','no_external_nic','workload_started')):
            raise ValueError('missing packet/startup evidence')
    if records[2].get('workload_started') is not False or records[2].get('policy_rejected') is not True or records[2].get('no_external_nic') is not True:
        raise ValueError('invalid policy did not block startup')
    for key in ('policy_sha256','firewall_sha256'):
        if any(not isinstance(r.get(key),str) or not re.fullmatch('[0-9a-f]{64}',r[key]) for r in records[:2]) or records[0][key]!=records[1][key]:
            raise ValueError('restored policy mismatch: '+key)
    return True

def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("--reviewed-guest",type=pathlib.Path,required=True)
    a.add_argument("--sha256",required=True)
    args=a.parse_args()
    image=args.reviewed_guest.resolve(strict=True)
    if not image.is_file() or not re.fullmatch("[0-9a-f]{64}",args.sha256):
        raise RuntimeError("reviewed guest image and digest required")
    with image.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=args.sha256:
            raise RuntimeError("guest digest mismatch")
    qemu=shutil.which("qemu-system-x86_64");qimg=shutil.which("qemu-img")
    if not qemu or not qimg:raise RuntimeError("QEMU unavailable")
    with tempfile.TemporaryDirectory(prefix="ops46-vm-") as d:
        disk=pathlib.Path(d)/"guest.raw"
        # Copy verified raw image, never attach the original writable.
        shutil.copyfile(image,disk)
        with disk.open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=args.sha256:
                raise RuntimeError("guest copy digest mismatch")
        result=subprocess.run([qemu,"-machine","q35,accel=tcg","-m","1024","-smp","2","-nic","none","-display","none","-monitor","none","-serial","stdio","-drive",f"file={disk},format=raw,if=virtio"],capture_output=True,text=True,timeout=600,check=True)
        records=parse_serial(result.stdout)
        verify(records)
        print("PASS guest serial acceptance evidence",flush=True)
if __name__=="__main__":main()
