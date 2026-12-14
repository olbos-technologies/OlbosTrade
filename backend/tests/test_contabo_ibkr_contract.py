"""OPS-4 static fail-closed contract; no broker or Docker required."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class IBKRMigrationContract(unittest.TestCase):
    def test_gateway_locked_and_private(self):
        text = (ROOT / "docker-compose.coolify.ibkr.yml").read_text()
        for value in (
            "profiles: [paper-handover]",
            "ghcr.io/gnzsnz/ib-gateway@sha256:827d7a5b8454ec19cff2abe0ae6983f15bde4a11c5d5dff4cd74d67ace85a3f2",
            'restart: "no"', "TRADING_MODE: paper", 'READ_ONLY_API: "yes"',
            "EXISTING_SESSION_DETECTED_ACTION: secondary", "TWOFA_TIMEOUT_ACTION: exit",
            'RELOGIN_AFTER_TWOFA_TIMEOUT: "no"', 'ALLOW_BLIND_TRADING: "no"',
            'VNC_SERVER_PASSWORD: ""', 'OPS4_HANDOVER_APPROVED:-no',
            'entrypoint: ["/bin/sh", "-ec"]', "exit 1",
            "gateway_settings:/home/ibgateway/Jts",
            "name: olbostrade_contabo_broker_private", "gateway_egress: {}",
            'expose: ["4004"]', "healthcheck:",
        ):
            self.assertIn(value, text)
        self.assertNotRegex(text, r"(?m)^    (ports|privileged|network_mode|labels|env_file):")
        self.assertNotIn("primaryoverride", text)
        self.assertNotIn("docker.sock", text)

    def test_ops3_remains_disconnected(self):
        for filename in ("docker-compose.coolify.yml", "docker-compose.coolify.prod.yml"):
            text = (ROOT / filename).read_text()
            for value in ('EXECUTION_ENABLED: "false"', 'IBKR_HOST: "127.0.0.1"',
                          'IBKR_PORT: "1"', "internal: true"):
                self.assertIn(value, text)
            self.assertEqual(text.count('test "$$#" -eq 2'), 2)
            self.assertNotIn("olbostrade_contabo_broker_private", text)
