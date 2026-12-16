"""OPS-4 static fail-closed contract; no broker or Docker required."""
from pathlib import Path
import unittest
import os
import subprocess
import tempfile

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
            'VNC_SERVER_PASSWORD: ""', 'DUAL_MODE: "no"', 'CUSTOM_CONFIG: "no"',
            'TWS_PASSWORD: ""', 'TWS_PASSWORD_FILE: /run/secrets/ibkr_password',
            'file: "${OPS4_PASSWORD_FILE:-', 'OPS4_HANDOVER_APPROVED:-no',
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


    def test_shell_preflight_always_locked(self):
        compose = (ROOT / "docker-compose.coolify.ibkr.yml").read_text()
        block = compose.split("    command:\n      - |\n", 1)[1].split("    secrets:\n", 1)[0]
        self.assertNotRegex(block.replace("$$", ""), r"\$")
        script = "\n".join(line[8:] for line in block.splitlines()).replace("$$", "$")
        with tempfile.TemporaryDirectory() as directory:
            password = Path(directory) / "dummy"
            password.write_text("synthetic-not-a-real-password")
            password.chmod(0o600)
            # Substitute only the fixed mount path for the disposable test.
            script = script.replace("/run/secrets/ibkr_password", str(password))
            env = dict(PATH=os.defpath, OPS4_HANDOVER_APPROVED="yes",
                       TRADING_MODE="paper", DUAL_MODE="no", GATEWAY_OR_TWS="gateway",
                       CUSTOM_CONFIG="no", READ_ONLY_API="yes",
                       EXISTING_SESSION_DETECTED_ACTION="secondary",
                       TWOFA_TIMEOUT_ACTION="exit", RELOGIN_AFTER_TWOFA_TIMEOUT="no",
                       ALLOW_BLIND_TRADING="no", VNC_SERVER_PASSWORD="",
                       TWS_USERID="dummy-user", TWS_PASSWORD="", TWS_PASSWORD_FILE=str(password))

            def run(overrides, expected):
                result = subprocess.run(["/bin/sh", "-ec", script],
                                        env={**env, **overrides}, capture_output=True,
                                        text=True, timeout=5)
                self.assertEqual(result.returncode, 1)
                self.assertIn(expected, result.stderr)
                self.assertNotIn("synthetic-not-a-real-password", result.stderr + result.stdout)

            run({}, "unconditional startup lock remains")
            for key, value, reason in (
                ("OPS4_HANDOVER_APPROVED", "no", "approval"),
                ("TRADING_MODE", "live", "trading-mode"),
                ("TRADING_MODE", "both", "trading-mode"),
                ("DUAL_MODE", "yes", "dual-mode"),
                ("GATEWAY_OR_TWS", "tws", "gateway-type"),
                ("CUSTOM_CONFIG", "yes", "custom-config"),
                ("READ_ONLY_API", "no", "read-only"),
                ("EXISTING_SESSION_DETECTED_ACTION", "primaryoverride", "session-policy"),
                ("TWOFA_TIMEOUT_ACTION", "restart", "mfa-timeout"),
                ("RELOGIN_AFTER_TWOFA_TIMEOUT", "yes", "mfa-relogin"),
                ("ALLOW_BLIND_TRADING", "yes", "blind-trading"),
                ("VNC_SERVER_PASSWORD", "dummy", "vnc"),
                ("TWS_USERID", "", "username"),
                ("TWS_PASSWORD", "dummy", "inline-password"),
                ("TWS_PASSWORD_FILE", "/wrong", "password-path"),
            ):
                with self.subTest(key=key, value=value):
                    run({key: value}, "preflight rejected: " + reason)
            password.chmod(0o644)
            run({}, "preflight rejected: password-permissions")
            password.unlink()
            run({}, "preflight rejected: password-file")
            password.touch(mode=0o600)
            run({}, "preflight rejected: password-file")
