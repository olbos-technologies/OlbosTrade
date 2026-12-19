"""Regression tests for the offline gateway-only namespace policy."""
import copy
import errno
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy/contabo"))
from ibkr_namespace_policy import render, static_hosts
from ibkr_isolated_daemon_lab import validate_disposable_target
from ibkr_dns_capture import QUERY


class NamespacePolicyTests(unittest.TestCase):
    def test_empty_default_deny(self):
        result = render([])
        self.assertEqual(result.count("policy drop;"), 3)
        self.assertIn("set ibkr4 { type ipv4_addr; }", result)
        self.assertNotIn("elements =", result)

    def test_resolver_denied_before_dnat_and_loopback(self):
        result = render([])
        self.assertIn("hook output priority -150", result)
        for rule in ("ip daddr 127.0.0.11 counter drop",
                     "udp dport 53 counter drop", "tcp dport 53 counter drop"):
            self.assertLess(result.index(rule), result.index('oifname "lo"'))
        self.assertEqual(result.count("meta nfproto ipv6 counter drop"), 2)

    def test_exact_remote_tuples_only(self):
        result = render([{"hostname": "ndc1.ibllc.com", "ipv4": "8.8.8.8"}])
        self.assertIn("elements = { 8.8.8.8 }", result)
        self.assertIn("ip daddr @ibkr4 tcp dport { 4000, 4001 } ct state { new, established }", result)
        self.assertIn("ip saddr @ibkr4 tcp sport { 4000, 4001 } ct state established", result)
        self.assertNotIn("4004", result)
        self.assertNotIn("443", result)

    def test_reject_unapproved_destinations(self):
        for host, address in (("not-ibkr.example", "8.8.8.8"),
                              ("ndc1.ibllc.com", "127.0.0.1"),
                              ("ndc1.ibllc.com", "8.8.8.0/24"),
                              ("ndc1.ibllc.com", "::1")):
            with self.subTest(host=host, address=address), self.assertRaises(ValueError):
                render([{"hostname": host, "ipv4": address}])

    def test_related_icmp_is_bound_to_approved_original_tcp_tuple(self):
        result = render([])
        self.assertIn("icmp type { destination-unreachable, time-exceeded } ct state related "
                      "ct original protocol tcp ct original ip daddr @ibkr4 "
                      "ct original proto-dst { 4000, 4001 } counter accept", result)
        self.assertNotIn("ct state related counter accept", result)

    def test_static_hosts_same_allowlist(self):
        entries = [{"hostname": "ndc1.ibllc.com", "ipv4": "8.8.8.8"}]
        self.assertEqual(static_hosts(entries * 2), ["ndc1.ibllc.com:8.8.8.8"])
        self.assertEqual(static_hosts([]), [])
        with self.assertRaises(ValueError):
            static_hosts([{"hostname": "ndc1.ibllc.com", "ipv4": "10.1.1.1"}])

    def test_only_exact_diagnostic_endpoint_may_initiate(self):
        expected = {
            "diag": dict(id="a"*64, network="b"*64, endpoint="c"*64,
                         veth="diag0", mac="02:00:00:00:00:01", ip="10.1.1.2"),
            "gateway": dict(id="d"*64, network="b"*64, endpoint="e"*64,
                            veth="gate0", mac="02:00:00:00:00:02", ip="10.1.1.3"),
        }
        result = render([], expected=expected, actual=copy.deepcopy(expected), interface="eth1")
        self.assertIn('iifname "eth1" ip saddr 10.1.1.2 ip daddr 10.1.1.3 tcp dport 4004 ct state { new, established }', result)
        self.assertIn('oifname "eth1" ip saddr 10.1.1.3 ip daddr 10.1.1.2 tcp sport 4004 ct state established', result)
        for opts in (dict(expected=expected), dict(expected=expected, actual=expected, interface="lo"),
                     dict(expected=expected, actual=expected, interface='x"; drop')):
            with self.assertRaises(ValueError):
                render([], **opts)
        changed = copy.deepcopy(expected)
        changed["diag"]["ip"] = "10.1.1.4"
        with self.assertRaises(ValueError):
            render([], expected=expected, actual=changed, interface="eth1")

    def test_dns_probe_classifies_kernel_denial(self):
        for proto in ("UDP", "TCP"):
            for code in (errno.EPERM, errno.EACCES):
                with self.subTest(proto=proto, code=code), patch("sys.argv", ["query", "127.0.0.11", "test.invalid", proto]), patch("socket.socket") as sock:
                    sock.return_value.__enter__.return_value.sendall.side_effect = PermissionError(code, "denied")
                    with self.assertRaises(SystemExit) as result:
                        exec(QUERY, {})
                    self.assertEqual(result.exception.code, 2)
        with patch("sys.argv", ["query", "127.0.0.11", "test.invalid", "UDP"]), patch("socket.socket") as sock:
            sock.return_value.__enter__.return_value.sendall.side_effect = OSError(errno.EIO, "unexpected I/O error")
            with self.assertRaises(OSError):
                exec(QUERY, {})

    def test_disposable_target_metadata(self):
        info = dict(Id="a"*64, State=dict(Running=True, Pid=123),
                    HostConfig=dict(Privileged=False, CapAdd=None,
                                    CapDrop=["NET_ADMIN", "NET_RAW"],
                                    SecurityOpt=["no-new-privileges=true"],
                                    PortBindings={}, RestartPolicy={"Name": "no"}),
                    Networks={"ops46-egress": {}, "ops46-private": {}})
        for option in ("no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"):
            candidate = copy.deepcopy(info)
            candidate["HostConfig"]["SecurityOpt"] = [option]
            candidate["HostConfig"]["CapDrop"] = ["CAP_NET_ADMIN", "CAP_NET_RAW"]
            self.assertEqual(validate_disposable_target(candidate, info["Id"]), 123)
        for key, value, reason in (
            ("SecurityOpt", [], "no new privileges"),
            ("SecurityOpt", ["no-new-privileges=false"], "no new privileges"),
            ("SecurityOpt", ["no-new-privileges=true", "no-new-privileges=false"], "no new privileges"),
            ("CapDrop", ["NET_ADMIN"], "required capability drops"),
            ("CapAdd", ["NET_ADMIN"], "no added capabilities"),
            ("Privileged", True, "not privileged"),
            ("PortBindings", {"4004/tcp": [{}]}, "no published ports"),
            ("RestartPolicy", {"Name": "always"}, "manual restart only"),
        ):
            candidate = copy.deepcopy(info)
            candidate["HostConfig"][key] = value
            with self.subTest(key=key, value=value), self.assertRaisesRegex(RuntimeError, reason):
                validate_disposable_target(candidate, info["Id"])
        for key, value, reason in (
            ("Id", "b"*64, "identity"),
            ("State", {"Running": True, "Pid": 1}, "running pid"),
            ("State", {"Running": False, "Pid": 123}, "running pid"),
            ("Networks", {"ops46-egress": {}}, "exact networks"),
            ("Networks", {**info["Networks"], "other": {}}, "exact networks"),
        ):
            candidate = copy.deepcopy(info)
            candidate[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, reason):
                validate_disposable_target(candidate, info["Id"])

    def test_lab_reaches_candidate_and_gateway_stays_locked(self):
        lab = (ROOT / "deploy/contabo/ibkr_network_lab.py").read_text()
        self.assertIn("render_namespace(", lab)
        self.assertIn("PASS independent namespace policy without host guard", lab)
        self.assertIn("PASS related ICMP original tuple enforcement", lab)
        self.assertIn("PASS exact diagnostic API path", lab)
        docker_lab = (ROOT / "deploy/contabo/ibkr_isolated_daemon_lab.py").read_text()
        self.assertIn("PASS actual Docker namespace DNS containment after restart", docker_lab)
        self.assertIn("pid=validate_disposable_target(info,expected_id)", docker_lab)
        compose = (ROOT / "docker-compose.coolify.ibkr.yml").read_text()
        self.assertIn("unconditional startup lock remains", compose)
        self.assertIn("Intentionally NO invocation", compose)


if __name__ == "__main__":
    unittest.main()
