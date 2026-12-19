"""Offline-only tests: never invoke Docker or vendor code."""
import copy
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy/contabo"))
from ibkr_vendor_dns_lab import DUMMY, check_container, decode_record, observation_records, require_runner


class VendorDnsLabTests(unittest.TestCase):
    def test_manual_hosted_first_attempt_only(self):
        env = dict(GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted",
                   GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                   GITHUB_RUN_ATTEMPT="1", OPS4_DNS_CAPTURE_APPROVAL="D1-OFFLINE-ONCE")
        self.assertTrue(require_runner(env, 0))
        self.assertFalse(require_runner({**env, "OPS4_DNS_CAPTURE_APPROVAL": "D1-CONTROLS-ONLY"}, 0))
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
            "Config": {"Healthcheck": {"Test": ["NONE"]}, "Env": [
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

    def test_bad_packet_does_not_discard_valid_observations(self):
        wire = struct.pack("!HHHHHH", 1, 256, 1, 0, 0, 0)
        wire += b"\x04cdc1\x05ibllc\x03com\0\x00\x01\x00\x01"
        records, malformed = observation_records(["UDP 00", "TCP " + wire.hex(), "not a valid record"])
        self.assertEqual(records, [("TCP", "cdc1.ibllc.com")])
        self.assertEqual(malformed, ["UDP 00", "invalid record format"])

    def test_controls_exit_precedes_vendor_start_and_sink_drops_privilege(self):
        script = (ROOT / "deploy/contabo/ibkr_vendor_dns_lab.py").read_text()
        self.assertLess(script.index("if not launch_vendor:"), script.index('vendor = subprocess.Popen'))
        self.assertIn('"--reuid=65534"', script)
        self.assertIn('"--bounding-set=-all"', script)
        workflow = (ROOT / ".github/workflows/ibkr-offline-dns.yml").read_text()
        self.assertIn("default: D1-CONTROLS-ONLY", workflow)
        self.assertIn("ops4-offline-capture", workflow)

    def test_no_automatic_vendor_run_or_production_unlock(self):
        workflow = (ROOT / ".github/workflows/ibkr-offline-dns.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("ibkr_vendor_dns_lab.py", workflow)
        compose = (ROOT / "docker-compose.coolify.ibkr.yml").read_text()
        self.assertIn("unconditional startup lock remains", compose)
        script = (ROOT / "deploy/contabo/ibkr_vendor_dns_lab.py").read_text()
        self.assertIn('if attest() != (prefix, identity):', script)
        self.assertIn('"--network=none"', script)


if __name__ == "__main__":
    unittest.main()
