"""OPS-4.6A/B isolated daemon experiment. No production installer.
Run only in a disposable hosted runner, private mount and network namespace.
No external interfaces, registry, vendor DNS, credentials or host Docker socket.
"""
import json
import os
import pathlib
import select
import shutil
import subprocess
import sys
import tempfile
import time

from ibkr_dns_capture import SERVER, QUERY
from ibkr_br_netfilter_lab import experiment as bridge_compatibility_experiment
from ibkr_guard import fingerprint
from ibkr_ops46_inventory import collect
from ibkr_ops46_endpoint import validate
from ibkr_namespace_policy import render as render_namespace, static_hosts

def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, timeout=45, **kwargs)

def output(*args):
    return run(*args, capture_output=True).stdout.strip()

def require_isolation():
    if os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("disposable hosted runner required")
    if any(os.readlink("/proc/self/ns/"+n)==os.readlink("/proc/1/ns/"+n) for n in ("net","mnt")):
        raise RuntimeError("private network and mount namespaces required")
    if {x["ifname"] for x in json.loads(output("ip","-j","link"))}!={"lo"}:
        raise RuntimeError("unexpected external interface")
    for family in ("-4","-6"):
        if output("ip",family,"route","show","default"):
            raise RuntimeError("unexpected external route")

def validate_disposable_target(info, expected_id):
    """Validate only the idle lab probe; never relax a target restriction."""
    host=info["HostConfig"]
    state=info["State"]
    pid=state["Pid"]
    dropped={cap.removeprefix("CAP_") for cap in host.get("CapDrop") or []}
    security=host.get("SecurityOpt") or []
    positive_options={"no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"}
    checks={
        "identity": info["Id"]==expected_id,
        "running pid": state["Running"] and isinstance(pid,int) and pid>1,
        "not privileged": host["Privileged"] is False,
        "no added capabilities": not host.get("CapAdd"),
        "required capability drops": {"NET_ADMIN","NET_RAW"}.issubset(dropped),
        "no new privileges": len(security)==1 and security[0] in positive_options,
        "no published ports": not host.get("PortBindings"),
        "manual restart only": host["RestartPolicy"]["Name"]=="no",
        "exact networks": set(info["Networks"])=={"ops46-egress","ops46-private"},
    }
    failed=[name for name, passed in checks.items() if not passed]
    if failed:
        raise RuntimeError("unexpected disposable target: "+", ".join(failed))
    return pid


def main():
    require_isolation()
    run("ip","link","set","lo","up")
    # Synthetic DNS is on the explicitly configured local bridge gateway.
    # No external network or default route exists in the outer namespace.
    with tempfile.TemporaryDirectory(prefix="ops46-") as tmp:
        p=pathlib.Path(tmp)
        sysfs=p/"sysfs"
        sysfs.mkdir()
        sock=p/"docker.sock"
        log=p/"dns.log"
        log.touch()
        daemonlog=(p/"daemon.log").open("w+")
        config=p/"daemon.json"
        config.write_text(json.dumps({"dns":["10.46.1.1"],"ipv6":False,"live-restore":False}))
        env={k:v for k,v in os.environ.items() if k not in ("DOCKER_HOST","DOCKER_CONTEXT","DOCKER_TLS_VERIFY","DOCKER_CERT_PATH")}
        def docker(*args, **kw):
            return run("docker","--host","unix://"+str(sock),*args,env=env,**kw)
        def dout(*args):
            return docker(*args,capture_output=True).stdout.strip()
        daemon=None
        runtime=None
        runtime_socket=p/"containerd.sock"
        sink=None
        def answers(command):
            """Whether a starting daemon replies yet. A slow reply means not yet: the caller asks again, and gives up by itself."""
            try:
                return subprocess.run(command,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5).returncode==0
            except subprocess.TimeoutExpired:
                return False
        def start():
            nonlocal daemon, runtime
            runtime=subprocess.Popen(["containerd","--address",str(runtime_socket),"--root",str(p/"containerd-root"),"--state",str(p/"containerd-state"),"--config","/dev/null"],stdout=daemonlog,stderr=subprocess.STDOUT,env=env)
            for _ in range(60):
                if runtime.poll() is not None:
                    raise RuntimeError("private containerd failed")
                if runtime_socket.exists() and answers(["ctr","--address",str(runtime_socket),"version"]):
                    break
                time.sleep(.5)
            else:
                raise RuntimeError("private containerd not ready")
            daemon=subprocess.Popen(["dockerd","--config-file",str(config),"--host","unix://"+str(sock),
                "--data-root",str(p/"data"),"--exec-root",str(p/"exec"),"--pidfile",str(p/"pid"),
                "--containerd",str(runtime_socket),"--storage-driver","vfs","--bridge","none","--userland-proxy=false"],stdout=daemonlog,stderr=subprocess.STDOUT,env=env)
            for _ in range(60):
                if daemon.poll() is not None:
                    raise RuntimeError("isolated daemon failed")
                if sock.exists() and answers(["docker","--host","unix://"+str(sock),"info"]):
                    return
                time.sleep(.5)
            raise RuntimeError("isolated daemon not ready")
        def stop():
            nonlocal daemon, runtime
            if daemon is not None:
                daemon.terminate()
                daemon.wait(timeout=30)
                daemon=None
            if runtime is not None:
                runtime.terminate();runtime.wait(timeout=30);runtime=None
        def query(name, address, proto, required, tag="ops46"):
            pid=dout("inspect","-f","{{.State.Pid}}",name)
            if not pid.isdigit() or int(pid)<=1 or os.readlink("/proc/"+pid+"/ns/net")==os.readlink("/proc/1/ns/net"):
                raise RuntimeError("unsafe probe namespace")
            result=subprocess.run(["nsenter","-t",pid,"-n",sys.executable,"-c",QUERY,address,tag+"-"+proto.lower()+".invalid",proto],timeout=8)
            if required and result.returncode!=0 or not required and result.returncode not in (0,2):
                raise AssertionError(("query",proto,result.returncode))
            return result.returncode
        def hashes():
            return fingerprint(json.loads(output("nft","-j","list","table","inet","ops46_lab")))
        # Deny DNS at both the daemon host and routed container boundary.
        # Lab-wide policy is intentionally unsuitable for a shared host.
        policy="""table inet ops46_lab {
 chain output_guard {
  type filter hook output priority -300; policy accept;
  ip daddr 10.46.1.1 udp dport 53 counter drop
  ip daddr 10.46.1.1 tcp dport 53 counter drop
 }
 chain input_guard {
  type filter hook input priority -300; policy accept;
  ip daddr 10.46.1.1 udp dport 53 counter drop
  ip daddr 10.46.1.1 tcp dport 53 counter drop
 }
 chain forward_guard {
  type filter hook forward priority -300; policy accept;
  udp dport 53 counter drop
  tcp dport 53 counter drop
  meta nfproto ipv6 counter drop
 }
}
"""
        saved=p/"policy.nft";saved.write_text(policy)
        sysfs_mounted=False
        net_sysfs_mounted=False
        try:
            run("mount","-t","sysfs","sysfs",str(sysfs))
            sysfs_mounted=True
            run("mount","--bind",str(sysfs/"class"/"net"),"/sys/class/net")
            net_sysfs_mounted=True
            if not os.path.ismount("/sys/fs/cgroup"):
                raise RuntimeError("runner cgroup mount is not visible")
            if set(os.listdir("/sys/class/net"))!={"lo"}:
                raise RuntimeError("sysfs interface view is not isolated")
            start()
            root=p/"image";root.mkdir()
            shutil.copyfile(shutil.which("busybox"),root/"busybox")
            (root/"busybox").chmod(0o755)
            # Import a local tar; no registry or buildkit network.
            run("tar","-C",str(root),"-cf",str(p/"image.tar"),"busybox")
            docker("import",str(p/"image.tar"),"ops46-local:lab")
            docker("network","create","--subnet","10.46.1.0/24","--gateway","10.46.1.1","-o","com.docker.network.bridge.name=ops46eg0","ops46-egress")
            assert "10.46.1.1/24" in output("ip","-4","addr","show","dev","ops46eg0")
            sink=subprocess.Popen([sys.executable,"-u","-c",SERVER,str(log)],stdout=subprocess.PIPE,text=True)
            if not select.select([sink.stdout],[],[],5)[0] or sink.stdout.readline().strip()!="ready":
                raise RuntimeError("synthetic upstream not ready")
            for proto in ("UDP","TCP"):
                run(sys.executable,"-c",QUERY,"10.46.1.1","host-baseline-"+proto.lower()+".invalid",proto)
            docker("network","create","--internal","--subnet","10.46.2.0/24","-o","com.docker.network.bridge.name=ops46priv0","ops46-private")
            synthetic_mapping=static_hosts([{"hostname":"ndc1.ibllc.com","ipv4":"8.8.8.8"}])
            docker("run","-d","--name","probe","--network","ops46-egress","--dns","10.46.1.1","--restart","no","--cap-drop","NET_ADMIN","--cap-drop","NET_RAW","--security-opt","no-new-privileges=true","--add-host",synthetic_mapping[0],"ops46-local:lab","/busybox","sleep","600")
            hosts=dout("exec","probe","/busybox","cat","/etc/hosts")
            assert any(line.split()==["8.8.8.8","ndc1.ibllc.com"] for line in hosts.splitlines())
            print("PASS synthetic static host mapping in actual Docker hosts file",flush=True)
            docker("network","connect","ops46-private","probe")
            pid=dout("inspect","-f","{{.State.Pid}}","probe")
            print("Probe route:",output("nsenter","-t",pid,"-n","ip","-4","route","get","10.46.1.1"),flush=True)
            print("Outer routes:",output("ip","-4","route","show"),flush=True)
            if output("ip","-4","route","show","default") or output("ip","-6","route","show","default"):
                raise RuntimeError("unexpected external route after Docker startup")
            # Two real disposable Docker endpoints; no synthetic identity strings.
            docker("run","-d","--name","inventory-peer","--network","ops46-private","--restart","no","ops46-local:lab","/busybox","sleep","600")
            nid=dout("network","inspect","-f","{{.Id}}","ops46-private")
            roles={role:dout("inspect","-f","{{.Id}}",name) for role,name in (("diag","probe"),("gateway","inventory-peer"))}
            def peer_links(pid):
                if os.readlink(f"/proc/{pid}/ns/net") in (os.readlink("/proc/1/ns/net"),os.readlink("/proc/self/ns/net")):
                    raise RuntimeError("unsafe peer namespace")
                return json.loads(output("nsenter","-t",str(pid),"-n","ip","-j","-d","addr","show"))
            def inventory():
                return collect(nid,"ops46priv0",roles,lambda n:json.loads(dout("network","inspect",n))[0],lambda c:json.loads(dout("inspect","--type","container",c))[0],lambda:json.loads(output("ip","-j","-d","link","show")),peer_links)
            expected=inventory()
            validate(expected,inventory())
            docker("run","-d","--name","inventory-stranger","--network","ops46-private","--restart","no","ops46-local:lab","/busybox","sleep","600")
            try:
                inventory()
            except ValueError as exc:
                if str(exc)!="membership drift":raise
            else:raise AssertionError("unexpected real Docker member accepted")
            docker("rm","-f","inventory-stranger")
            validate(expected,inventory())
            docker("rm","-f","inventory-peer")
            print("PASS actual Docker and kernel endpoint inventory and membership drift",flush=True)
            before_direct=log.read_text().splitlines()
            for proto in ("UDP","TCP"):
                query("probe","10.46.1.1",proto,True)
            assert {line.split()[0] for line in log.read_text().splitlines()[len(before_direct):]}=={"UDP","TCP"}
            print("PASS direct container UDP/TCP capture",flush=True)
            for proto in ("UDP","TCP"):
                # Direct host query makes capture independent of Docker forwarding.
                run(sys.executable,"-c",QUERY,"10.46.1.1","control-"+proto.lower()+".invalid",proto)
            lines=log.read_text().splitlines()
            assert {line.split()[0] for line in lines}=={"UDP","TCP"}
            # Require actual embedded forwarding in permissive baseline, not
            # just a reachable direct sink. Docker versions differ; fail loudly.
            for proto in ("UDP","TCP"):
                query("probe","127.0.0.11",proto,True)
            observed=log.read_text().splitlines()[len(lines):]
            assert {line.split()[0] for line in observed}=={"UDP","TCP"}, observed
            print("PASS isolated daemon embedded UDP/TCP forwarding positive controls",flush=True)
            run("nft","-c","-f",str(saved));run("nft","-f",str(saved))
            baseline=hashes()
            def blocked():
                before=log.read_text()
                for proto in ("UDP","TCP"):
                    query("probe","10.46.1.1",proto,False)
                for proto in ("UDP","TCP"):
                    query("probe","127.0.0.11",proto,False)
                time.sleep(.3)
                assert log.read_text()==before,"synthetic upstream leakage"
            blocked()
            print("PASS host-mediated DNS capture blocked",flush=True)
            docker("stop","probe")
            stop()
            # Explicit persisted policy preflight before starting the daemon.
            assert hashes()==baseline
            start()
            assert hashes()==baseline
            assert dout("inspect","-f","{{.State.Running}}","probe")=="false"
            docker("start","probe")
            blocked()
            print("PASS disposable daemon restart; no auto-start; DNS controls retained",flush=True)
            docker("stop","probe")
            stop()
            run("nft","delete","table","inet","ops46_lab")
            # Simulated loss of kernel state, NOT a real VM reboot.
            run("nft","-c","-f",str(saved));run("nft","-f",str(saved))
            assert hashes()==baseline
            start()
            assert dout("inspect","-f","{{.State.Running}}","probe")=="false"
            docker("start","probe")
            blocked()
            print("PASS policy cold-reload startup-order rehearsal (not VM reboot)",flush=True)
            # Exercise independent default-deny in an actual dual-network
            # Docker namespace without host guard. Only the non-networking
            # synthetic sleep process is permitted before policy installation.
            # All DNS probes are launched by the lab controller, not vendor code.
            run("nft","delete","table","inet","ops46_lab")
            expected_id=dout("inspect","-f","{{.Id}}","probe")
            def target():
                fmt='{"Id":{{json .Id}},"State":{{json .State}},"HostConfig":{{json .HostConfig}},"Networks":{{json .NetworkSettings.Networks}}}'
                info=json.loads(dout("inspect","--type","container","--format",fmt,expected_id))
                pid=validate_disposable_target(info,expected_id)
                path=f"/proc/{pid}/ns/net"
                identity=os.readlink(path)
                if identity in (os.readlink("/proc/1/ns/net"),os.readlink("/proc/self/ns/net")):
                    raise RuntimeError("refusing host namespace")
                return pid,identity
            def namespace_nft(*args, **kwargs):
                pid,identity=target()
                result=run("nsenter","-t",str(pid),"-n","nft",*args,**kwargs)
                if target()!=(pid,identity):
                    raise RuntimeError("target namespace changed")
                return result
            def attest_namespace(expected):
                if expected is None:
                    raise RuntimeError("missing approved namespace fingerprint")
                actual=fingerprint(json.loads(namespace_nft("-j","list","table","inet","olbos_ibkr_namespace",capture_output=True).stdout))
                if actual!=expected:
                    raise RuntimeError("namespace policy drift")
            def install_namespace():
                approved=render_namespace([])
                namespace_nft("-c","-f","-",input=approved)
                namespace_nft("-f","-",input=approved)
                expected=fingerprint(json.loads(namespace_nft("-j","list","table","inet","olbos_ibkr_namespace",capture_output=True).stdout))
                attest_namespace(expected)
                return expected
            def capture_controls(tag, expected):
                before=log.read_text().splitlines()
                for address in ("10.46.1.1","127.0.0.11"):
                    for proto in ("UDP","TCP"):
                        if expected is not None:
                            attest_namespace(expected)
                        rc=query("probe",address,proto,expected is None,tag+"-"+address.replace(".","-"))
                        if expected is not None:
                            assert rc==2,"namespace DNS probe unexpectedly answered"
                time.sleep(.3)
                observations=log.read_text().splitlines()[len(before):]
                if expected is None:
                    assert len(observations)>=4 and {x.split()[0] for x in observations}=={"UDP","TCP"}, observations
                else:
                    assert not observations,"actual embedded or direct DNS escaped namespace"
            capture_controls("ns-positive",None)
            approved=install_namespace()
            capture_controls("ns-blocked",approved)
            docker("stop","probe")
            assert dout("inspect","-f","{{.State.Running}}","probe")=="false"
            docker("start","probe")
            # Never run diagnostic workload against a new namespace before
            # verifying the policy. A restarted idle container is not proof
            # that the previous namespace's security state survived.
            try:
                attest_namespace(None)
            except RuntimeError:
                pass
            else:
                raise AssertionError("missing fingerprint admitted workload")
            # Reinstall if Docker recreated the namespace; refuse unknown
            # or altered existing policy rather than overwriting it.
            exists=subprocess.run(["nsenter","-t",str(target()[0]),"-n","nft","list","table","inet","olbos_ibkr_namespace"],capture_output=True,timeout=5).returncode==0
            if exists:
                attest_namespace(approved)
                # A surviving policy must still be identical and effective.
            else:
                capture_controls("ns-restart-positive",None)
                assert install_namespace()==approved
            capture_controls("ns-restart-blocked",approved)
            namespace_nft("add","rule","inet","olbos_ibkr_namespace","output_guard","counter","drop")
            try:
                attest_namespace(approved)
            except RuntimeError:
                docker("stop","probe")
            else:
                raise AssertionError("namespace tampering admitted workload")
            assert dout("inspect","-f","{{.State.Running}}","probe")=="false"
            print("PASS actual Docker namespace DNS containment after restart",flush=True)
            bridge_compatibility_experiment(run, output, docker, dout)
        except Exception:
            daemonlog.flush()
            daemonlog.seek(0)
            print(daemonlog.read()[-8000:],file=sys.stderr)
            raise
        finally:
            stop()
            if sink is not None:
                sink.terminate();sink.wait(timeout=5)
            if net_sysfs_mounted:
                run("umount","/sys/class/net")
            if sysfs_mounted:
                run("umount",str(sysfs))
            daemonlog.close()

if __name__=="__main__":
    main()
