"""Offline-only tests: never invoke Docker or vendor code."""
import copy
import struct
import sys
import unittest
import os
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy/contabo"))
import ibkr_vendor_dns_lab as lab
from ibkr_vendor_dns_lab import DUMMY, provenance, question_type, seed_jts, seed_settings, seed_summary, jts_peer_region, check_container, decode_record, main, observed_names, report, require_runner, vendor_window


class VendorDnsLabTests(unittest.TestCase):
    def test_manual_hosted_first_attempt_only(self):
        env = dict(GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted",
                   GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                   GITHUB_RUN_ATTEMPT="1", OPS4_DNS_CAPTURE_APPROVAL="D1-CONTROLS-ONLY")
        self.assertEqual(require_runner(env, 0), "controls")
        once = {**env, "OPS4_DNS_CAPTURE_APPROVAL": "D1-OFFLINE-ONCE"}
        self.assertEqual(require_runner(once, 0), "vendor")
        for bad in ("", "D1-OFFLINE", "d1-offline-once", "D1-OFFLINE-ONCE ", "yes"):
            with self.subTest(approval=bad), self.assertRaises(RuntimeError):
                require_runner({**env, "OPS4_DNS_CAPTURE_APPROVAL": bad}, 0)
        # The vendor approval does not relax any runner condition, and nothing
        # touches Docker when the gate refuses.
        for key in once:
            with self.subTest(vendor_key=key), self.assertRaises(RuntimeError):
                require_runner({**once, key: "wrong"}, 0)
            wrong = {k: v for k, v in once.items() if k != key}
            with patch("ibkr_vendor_dns_lab.os.environ", wrong), \
                    patch("ibkr_vendor_dns_lab.os.geteuid", return_value=0), \
                    patch("ibkr_vendor_dns_lab.subprocess.run") as run, \
                    patch("ibkr_vendor_dns_lab.subprocess.Popen") as popen:
                with self.assertRaises(RuntimeError):
                    main()
                run.assert_not_called()
                popen.assert_not_called()
        for key in env:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                require_runner({**env, key: "wrong"}, 0)
        with self.assertRaises(RuntimeError):
            require_runner(env, 1000)

    def test_container_gate_rejects_unsafe_metadata(self):
        info = {
            "Image": "sha256:expected", "State": {"Running": True, "Pid": 123},
            "HostConfig": {"NetworkMode": "none", "RestartPolicy": {"Name": "no"},
                           "Privileged": False, "CapAdd": None,
                           "CapDrop": ["CAP_NET_ADMIN", "CAP_NET_RAW"],
                           "SecurityOpt": ["no-new-privileges=true"], "PortBindings": {},
                           "Binds": None, "PidMode": "", "IpcMode": "private",
                           "Dns": ["127.0.0.1"]},
            "NetworkSettings": {"Networks": {"none": {}}}, "Mounts": [],
            "Config": {"Entrypoint": ["/bin/sh"], "Cmd": ["-c", "exec sleep 600"],
                       "Healthcheck": {"Test": ["NONE"]}, "Env": [
                "TWS_USERID="+DUMMY, "TWS_PASSWORD="+DUMMY, "TWS_PASSWORD_FILE=",
                "TWS_USERID_FILE=", "READ_ONLY_API=yes", "TRADING_MODE=paper"]},
        }
        self.assertEqual(check_container(info, "sha256:expected"), 123)
        for key, bad in (("NetworkMode", "host"), ("RestartPolicy", {"Name": "always"}),
                         ("Privileged", True), ("CapAdd", ["NET_ADMIN"]),
                         ("CapDrop", ["NET_RAW"]), ("SecurityOpt", ["no-new-privileges=false"]),
                         ("PortBindings", {"4004/tcp": [{}]}), ("Binds", ["/:/host"]),
                         ("PidMode", "host"), ("IpcMode", "host"), ("Dns", ["8.8.8.8"])):
            candidate = copy.deepcopy(info)
            candidate["HostConfig"][key] = bad
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                check_container(candidate, "sha256:expected")
        for key, bad in (("Mounts", [{"Type": "bind"}]), ("Image", "sha256:wrong"),
                         ("NetworkSettings", {"Networks": {"none": {}, "other": {}}})):
            candidate = copy.deepcopy(info)
            candidate[key] = bad
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                check_container(candidate, "sha256:expected")
        for key, bad in (("Entrypoint", ["/home/ibgateway/scripts/run.sh"]), ("Cmd", ["other"])):
            candidate = copy.deepcopy(info)
            candidate["Config"][key] = bad
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                check_container(candidate, "sha256:expected")
        candidate = copy.deepcopy(info)
        candidate["Config"]["Env"][0] = "TWS_USERID=not-dummy"
        with self.assertRaises(RuntimeError):
            check_container(candidate, "sha256:expected")
        candidate = copy.deepcopy(info)
        candidate["Config"]["Healthcheck"]["Test"] = ["CMD", "unsafe"]
        with self.assertRaises(RuntimeError):
            check_container(candidate, "sha256:expected")

    def test_capture_parser(self):
        wire = struct.pack("!HHHHHH", 1, 256, 1, 0, 0, 0)
        wire += b"\x04CdC1\x05ibllc\x03com\0\x00\x01\x00\x01"
        self.assertEqual(decode_record("UDP " + wire.hex()), ("UDP", "cdc1.ibllc.com"))
        self.assertEqual(decode_record("TCP " + wire.hex()), ("TCP", "cdc1.ibllc.com"))
        for line in ("UDP 00", "X " + wire.hex(), "TCP " + wire[:-3].hex()):
            with self.assertRaises(ValueError):
                decode_record(line)

    def test_controls_workflow_cannot_start_vendor_and_sink_drops_privilege(self):
        script = (ROOT / "deploy/contabo/ibkr_vendor_dns_lab.py").read_text()
        workflow = (ROOT / ".github/workflows/ibkr-offline-dns.yml").read_text()
        self.assertNotIn("D1-OFFLINE-ONCE", workflow)
        self.assertEqual(script.count("subprocess.Popen("), 1)  # local DNS sink only
        self.assertEqual(script.count('"exec", "--detach"'), 1)  # the one vendor start
        # The vendor command is launched only from vendor_window, which main
        # calls only on the "vendor" branch.
        main_src = script[script.index("def main"):]
        self.assertNotIn("VENDOR_CMD", main_src)
        self.assertEqual(main_src.count("vendor_window("), 1)
        self.assertIn('if mode == "controls":', main_src)
        self.assertIn('"--reuid=65534"', script)
        self.assertIn('"--bounding-set=-all"', script)
        self.assertIn("default: D1-CONTROLS-ONLY", workflow)
        self.assertIn("environment: ops4-offline-controls", workflow)
        self.assertNotIn("ops4-offline-capture", workflow)
        self.assertIn("inputs.approval == 'D1-CONTROLS-ONLY'", workflow)

    def test_vendor_window_runs_once_attests_each_poll_and_summarises(self):
        import tempfile
        capture = Path(tempfile.mkdtemp()) / "c.log"
        def rec(proto, name):
            wire = struct.pack("!HHHHHH", 1, 256, 1, 0, 0, 0)
            wire += b"".join(bytes([len(x)]) + x.encode() for x in name.split(".")) + b"\0\x00\x01\x00\x01"
            return proto + " " + wire.hex()
        capture.write_text("\n".join([rec("UDP", lab.CONTROL), rec("UDP", "Cdc1.ibllc.com"),
                                      rec("TCP", "api.ibkr.com"), "junk"]) + "\n")
        calls, attests = [], []
        def docker(*a, **k):
            calls.append(a)
            class R: stdout = "Peer=cdc1.ibllc.com:4001\nRegion=usr\n" if a[:3] == ("exec", "c" * 64, "sh") else "PID USER COMMAND\n1 root sleep\n"
            return R()
        now = [0.0]
        def clock(): return now[0]
        def sleep(n): now[0] += n
        class Sink:
            def poll(self): return None
        result = vendor_window(docker, "c" * 64, capture, lambda: attests.append(1), Sink(), sleep, clock)
        self.assertEqual(calls[0], ("exec", "--detach", "c" * 64, lab.VENDOR_CMD))
        self.assertEqual(sum(1 for c in calls if c[:2] == ("exec", "--detach")), 1)
        self.assertEqual(result["jts_peer_region_after"], ["Peer=cdc1.ibllc.com:4001", "Region=usr"])
        self.assertEqual(len(attests), lab.WINDOW_SECONDS // lab.POLL_SECONDS)
        self.assertEqual(result["names"], ["api.ibkr.com", "cdc1.ibllc.com"])
        self.assertEqual((result["queries"], result["malformed"]), (4, 1))
        self.assertEqual(result["protocols"], ["TCP", "UDP"])
        self.assertEqual(result["qtypes"], {"api.ibkr.com": ["A"], "cdc1.ibllc.com": ["A"]})
        self.assertEqual(observed_names("")["names"], [])

    def test_vendor_window_aborts_on_drift_dead_sink_or_oversize_log(self):
        import tempfile
        capture = Path(tempfile.mkdtemp()) / "c.log"
        capture.touch()
        docker = lambda *a, **k: None
        class Dead:
            def poll(self): return 1
        class Live:
            def poll(self): return None
        def drift(): raise RuntimeError("unexpected interface")
        def ticker():
            counter = iter(range(0, 10_000))
            return lambda: next(counter) * 100.0  # window ends after 2 polls
        with self.assertRaises(RuntimeError):
            vendor_window(docker, "c", capture, drift, Live(), lambda n: None, ticker())
        with self.assertRaises(RuntimeError):
            vendor_window(docker, "c", capture, lambda: None, Dead(), lambda n: None, ticker())
        capture.write_bytes(b"x" * (lab.MAX_CAPTURE_BYTES + 1))
        ticks = iter(range(0, 1000, 1))
        with self.assertRaises(RuntimeError):
            vendor_window(docker, "c", capture, lambda: None, Live(), lambda n: None, lambda: next(ticks))

    def test_qtypes_and_provenance_are_recorded(self):
        def rec(name, qtype):
            wire = struct.pack("!HHHHHH", 1, 256, 1, 0, 0, 0)
            wire += b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack("!HH", qtype, 1)
            return "UDP " + wire.hex()
        text = "\n".join([rec("a.example", 1), rec("a.example", 28), rec("b.example", 999), rec(lab.CONTROL, 1)])
        summary = observed_names(text)
        self.assertEqual(summary["qtypes"], {"a.example": ["A", "AAAA"], "b.example": ["TYPE999"]})
        self.assertEqual(question_type(rec("a.example", 28)), "AAAA")
        prov = provenance({"GITHUB_RUN_ID": "7", "GITHUB_SHA": "abc", "OPS4_DNS_CAPTURE_APPROVAL": "D1-OFFLINE-ONCE",
                           "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": "refs/heads/main"})["provenance"]
        self.assertEqual(prov["image"], lab.IMAGE)
        self.assertEqual((prov["run_id"], prov["sha"], prov["attempt"]), ("7", "abc", "1"))
        self.assertEqual(provenance({})["provenance"]["run_id"], "")

    def test_report_writes_then_fails_closed_when_nothing_observed(self):
        import json, os, tempfile
        out = Path(tempfile.mkdtemp()) / "o.json"
        with patch.dict(os.environ, {"OPS4_CAPTURE_OUTPUT": str(out)}):
            with self.assertRaises(RuntimeError):
                report({"names": []})
            self.assertEqual(json.loads(out.read_text())["names"], [])
            report({"names": ["a.example"]})

    def test_vendor_workflow_is_separately_gated(self):
        wf = (ROOT / ".github/workflows/ibkr-offline-dns-capture.yml").read_text()
        for needle in ("workflow_dispatch:", "environment: ops4-offline-capture",
                       "github.ref == 'refs/heads/main'", "github.run_attempt == 1",
                       "inputs.approval == 'D1-OFFLINE-ONCE'", "persist-credentials: false",
                       "contents: read", "sha256:5b91c20fcf1f4fd6374ed18e1999ac0947b0824e286425bcc8d01fe4ea6c47bf"):
            self.assertIn(needle, wf)
        for banned in ("pull_request", "push:", "schedule:", "secrets.", "ops4-offline-controls"):
            self.assertNotIn(banned, wf)
        self.assertEqual(wf.count("python3 deploy/contabo/ibkr_vendor_dns_lab.py"), 1)

    def test_no_automatic_vendor_run_or_production_unlock(self):
        workflow = (ROOT / ".github/workflows/ibkr-offline-dns.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("ibkr_vendor_dns_lab.py", workflow)
        compose = (ROOT / "docker-compose.coolify.ibkr.yml").read_text()
        self.assertIn("unconditional startup lock remains", compose)
        script = (ROOT / "deploy/contabo/ibkr_vendor_dns_lab.py").read_text()
        self.assertIn('if attest() != (prefix, identity) or sink.poll() is not None:', script)
        self.assertIn('"--network=none"', script)

    # ── Option A experiment: seeding the remembered server (G2_ALLOWLIST_OPTIONS.md) ──────────────────────────────────────

    def test_seed_settings_are_validated_and_only_for_the_vendor_run(self):
        self.assertEqual(seed_settings({}, "vendor"), ("none", "Communication"))
        self.assertEqual(seed_settings({"OPS4_SEED_PEER": "seeded", "OPS4_SEED_SECTION": "Logon"}, "vendor"), ("seeded", "Logon"))
        self.assertEqual(seed_settings({"OPS4_SEED_PEER": "none"}, "controls"), ("none", "Communication"))
        for env, mode in (({"OPS4_SEED_PEER": "seeded"}, "controls"), ({"OPS4_SEED_PEER": "yes"}, "vendor"), ({"OPS4_SEED_PEER": "SEEDED"}, "vendor"),
                          ({"OPS4_SEED_PEER": "seeded", "OPS4_SEED_SECTION": "x; rm"}, "vendor"), ({"OPS4_SEED_SECTION": "Other"}, "vendor"),
                          ({"OPS4_SEED_SECTION": "Communication]\nPeer=evil"}, "vendor")):
            with self.subTest(env=env, mode=mode), self.assertRaises(RuntimeError):
                seed_settings(env, mode)

    def test_the_seed_is_a_fixed_two_line_write_with_constants_as_arguments(self):
        calls = []
        seed_jts(lambda *a, **k: calls.append(a), "c" * 64, "Communication")
        self.assertEqual(calls, [("exec", "c" * 64, "sh", "-c", lab.SEED_SCRIPT, "sh", lab.JTS_DIR, lab.JTS_INI, "Communication",
                                  "cdc1.ibllc.com:4001", "usr")])
        with self.assertRaises(RuntimeError):
            seed_jts(lambda *a, **k: None, "c" * 64, "Other")
        self.assertEqual((lab.SEED_PEER, lab.SEED_REGION), ("cdc1.ibllc.com:4001", "usr"))
        self.assertNotIn("cdc1", lab.SEED_SCRIPT)                    # values travel as arguments, never inside the script text

    def test_the_seed_script_writes_exactly_the_two_lines_and_never_overwrites(self):
        import subprocess, tempfile
        d = tempfile.mkdtemp()
        ini = os.path.join(d, "Jts", "jts.ini")
        argv = ["sh", "-c", lab.SEED_SCRIPT, "sh", os.path.join(d, "Jts"), ini, "Communication", lab.SEED_PEER, lab.SEED_REGION]
        self.assertEqual(subprocess.run(argv, capture_output=True).returncode, 0)
        self.assertEqual(Path(ini).read_text(), "[Communication]\nPeer=cdc1.ibllc.com:4001\nRegion=usr\n")
        Path(ini).write_text("existing")
        self.assertNotEqual(subprocess.run(argv, capture_output=True).returncode, 0)     # an existing file is never replaced
        self.assertEqual(Path(ini).read_text(), "existing")

    def test_the_readback_reports_only_peer_and_region_lines(self):
        class R:
            stdout = "Peer=ndc1.ibllc.com:4001\nRegion=usr\nPassword=hunter2\nPeer=a;b\n" + "Peer=x\n" * 20
        lines = jts_peer_region(lambda *a, **k: R(), "c" * 64)
        self.assertEqual(lines[:4], ["Peer=ndc1.ibllc.com:4001", "Region=usr", "(unexpected line)", "(unexpected line)"])
        self.assertEqual(len(lines), 10)
        self.assertNotIn("hunter2", " ".join(lines))

    def test_seed_summary_and_ordering_in_main(self):
        self.assertEqual(seed_summary("none", "Logon"), {"mode": "none", "section": None, "peer": None, "region": None})
        self.assertEqual(seed_summary("seeded", "Logon"), {"mode": "seeded", "section": "Logon", "peer": "cdc1.ibllc.com:4001", "region": "usr"})
        script = (ROOT / "deploy/contabo/ibkr_vendor_dns_lab.py").read_text()
        main_src = script[script.index("def main"):]
        self.assertEqual(main_src.count("seed_jts("), 1)
        self.assertLess(main_src.index("seed_jts("), main_src.index("vendor_window("))      # seeded BEFORE the vendor starts
        self.assertIn('if seed == "seeded":', main_src)
        self.assertLess(main_src.index('if mode == "controls":'), main_src.index("seed_jts("))   # never in a controls-only run
        self.assertEqual(script.count('"exec", "--detach"'), 1)

    def test_the_capture_workflow_passes_the_seed_choice_and_the_provenance_variables(self):
        wf = (ROOT / ".github/workflows/ibkr-offline-dns-capture.yml").read_text()
        for needle in ("seed_peer:", "default: none", "- seeded", "seed_section:", "default: Communication", "- Logon", "- IBGateway",
                       "OPS4_SEED_PEER: ${{ inputs.seed_peer }}", "OPS4_SEED_SECTION: ${{ inputs.seed_section }}",
                       "GITHUB_RUN_ID,GITHUB_SHA", "OPS4_SEED_PEER,OPS4_SEED_SECTION", "environment: ops4-offline-capture"):
            self.assertIn(needle, wf)
        self.assertEqual(wf.count("python3 deploy/contabo/ibkr_vendor_dns_lab.py"), 1)
        controls = (ROOT / ".github/workflows/ibkr-offline-dns.yml").read_text()
        self.assertNotIn("seed", controls)


if __name__ == "__main__":
    unittest.main()
