"""Static contract for the private backend-to-Gateway compose candidates. Nothing is started; `docker compose config` only renders."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "contabo"))
import gateway_startup_gate as gate

BASE = ROOT / "docker-compose.coolify.prod.yml"
OVERLAY = ROOT / "docker-compose.coolify.prod-private.yml"
LOCKED = ROOT / "docker-compose.coolify.ibkr.yml"
ISOLATED = ROOT / "docker-compose.coolify.ibkr-isolated.yml"
ENV = {"PRIVATE_GATEWAY_IP": "10.45.0.3", "PRIVATE_BACKEND_IP": "10.45.0.2", "PRIVATE_PATH_APPROVED": "no",
       "PROD_DB_PASSWORD": "a" * 64, "PROD_OPERATOR_KEY": "k", "PROD_PROXY_SECRET": "p", "PROD_DASH_USER": "u",
       "PROD_DASH_PASS": "p", "PROD_TRADING_CAPITAL_ANCHOR": "200000", "PATH": os.environ.get("PATH", "")}


def command_block(text, service_start):
    """The `command: ... |` shell block of the first service command after `service_start`."""
    start = text.index(service_start)
    m = re.search(r"    command:\n(?:      - /bin/sh\n      - -ec\n)?      - \|\n((?:        .*\n)+?)    (?:volumes|networks|secrets):", text[start:])
    return m.group(1)


def compose_json(*files, profile):
    out = subprocess.run(["docker", "compose", *[x for f in files for x in ("-f", str(f))], "--profile", profile,
                          "config", "--format", "json"], capture_output=True, text=True, env=ENV, timeout=60)
    if out.returncode != 0:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def have_compose():
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class BackendOverlay(unittest.TestCase):
    def test_command_differs_from_base_only_by_the_two_declared_changes(self):
        base = command_block(BASE.read_text(), "  backend:")
        over = command_block(OVERLAY.read_text(), "  backend:")
        expected = base.replace('test "$$#" -eq 2', 'test "$$#" -eq 3').replace(
            '        test "$$EXECUTION_ENABLED" = false\n',
            '        test "$$EXECUTION_ENABLED" = true\n        test "$$BROKER_WRITES_ENABLED" = host-approval\n'
            '        test "$$IBKR_TRADING_MODE" = paper\n'
            '        test "$$PRIVATE_PATH_APPROVED" = yes\n')
        self.assertNotEqual(expected, base)
        self.assertEqual(over, expected)
        # The default-route checks that make the broker bridge safe are still there.
        self.assertIn("/proc/net/route", over)
        self.assertIn("/proc/net/ipv6_route", over)

    def test_trading_needs_the_owners_file_and_the_base_stays_off(self):
        """The one accepted pair: broker writes decided by the host's approval file. Never an unconditional `true`."""
        for path in (OVERLAY, CombinedForCoolify.COMBINED):
            text = path.read_text()
            self.assertEqual(re.findall(r"(?m)^      BROKER_WRITES_ENABLED: (.*)$", text), ['"host-approval"'])
            self.assertEqual(re.findall(r"(?m)^      EXECUTION_ENABLED: (.*)$", text), ['"true"'])
        self.assertIn('IBKR_TRADING_MODE: paper', CombinedForCoolify.COMBINED.read_text())
        self.assertIn('BROKER_WRITES_ENABLED: "false"', BASE.read_text())
        self.assertIn('EXECUTION_ENABLED: "false"', BASE.read_text())

    def test_overlay_does_not_expose_anything(self):
        text = OVERLAY.read_text()
        keys = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        for key in ("IBKR_TRADING_MODE", "BROKER_WRITES_HOST_MARKER_DIR", "volumes", "ports", "network_mode", "privileged", "cap_add",
                    "BROKER_ENCRYPTION_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY", "extra_hosts", "dns", "pid", "ipc"):
            self.assertNotRegex(keys, rf"(?m)^\s+{key}:", key)
        self.assertNotIn("docker.sock", keys)
        self.assertNotIn("internal: false", keys)
        self.assertIn('IBKR_PORT: "4004"', text)
        # Addresses are required and unguessable: no default, no hostname.
        self.assertRegex(text, r'IBKR_HOST: "\$\{PRIVATE_GATEWAY_IP:\?')
        self.assertRegex(text, r'ipv4_address: "\$\{PRIVATE_BACKEND_IP:\?')
        self.assertIn('PRIVATE_PATH_APPROVED: "${PRIVATE_PATH_APPROVED:-no}"', text)
        self.assertIn("external: true", text)
        self.assertIn("name: olbostrade_contabo_broker_private", text)

    def test_deployed_candidates_stay_disconnected(self):
        for path in (BASE, ROOT / "docker-compose.coolify.yml", LOCKED):
            self.assertNotIn("prod-private", path.read_text())
        base = BASE.read_text()
        self.assertNotIn("olbostrade_contabo_broker_private", base)
        self.assertIn('IBKR_HOST: "127.0.0.1"', base)

    @unittest.skipUnless(have_compose(), "docker compose CLI absent; CI has it")
    def test_rendered_merge(self):
        d = compose_json(BASE, OVERLAY, profile="commission")
        backend = d["services"]["backend"]
        self.assertEqual(set(backend["networks"]), {"isolated", "broker"})
        self.assertEqual(backend["networks"]["broker"]["ipv4_address"], "10.45.0.2")
        self.assertEqual(backend["environment"]["IBKR_HOST"], "10.45.0.3")
        self.assertEqual(backend["environment"]["IBKR_PORT"], "4004")
        self.assertEqual(backend["environment"]["BROKER_WRITES_ENABLED"], "host-approval")
        self.assertEqual(backend["environment"]["EXECUTION_ENABLED"], "true")
        self.assertEqual(backend["environment"]["PRIVATE_PATH_APPROVED"], "no")  # default: the backend refuses to start
        self.assertEqual({v["target"] for v in backend["volumes"]}, {"/app/ml/model_registry", "/host-olbos"})
        host_mount = next(v for v in backend["volumes"] if v["target"] == "/host-olbos")
        self.assertTrue(host_mount["read_only"])
        self.assertFalse(host_mount.get("bind", {}).get("create_host_path", False))  # older Compose omits a false value
        self.assertIn("create_host_path: false", BASE.read_text())  # so the absence above cannot hide a removed setting
        self.assertNotIn("ports", backend)
        self.assertTrue(d["networks"]["isolated"]["internal"])
        self.assertTrue(d["networks"]["broker"]["external"])
        # db and frontend never join the broker bridge.
        for name in ("db", "frontend"):
            self.assertEqual(set(d["services"][name]["networks"]), {"isolated"})

    @unittest.skipUnless(have_compose(), "docker compose CLI absent; CI has it")
    def test_missing_addresses_refuse_to_render(self):
        for missing in ("PRIVATE_GATEWAY_IP", "PRIVATE_BACKEND_IP", "PROD_TRADING_CAPITAL_ANCHOR"):
            env = {k: v for k, v in ENV.items() if k != missing}
            out = subprocess.run(["docker", "compose", "-f", str(BASE), "-f", str(OVERLAY), "--profile", "commission",
                                  "config"], capture_output=True, text=True, env=env, timeout=60)
            self.assertNotEqual(out.returncode, 0, missing)
            self.assertIn(missing, out.stderr)


class CombinedForCoolify(unittest.TestCase):
    COMBINED = ROOT / "docker-compose.coolify.prod-private-combined.yml"

    def test_the_backend_command_is_the_overlays(self):
        self.assertEqual(command_block(self.COMBINED.read_text(), "  backend:"), command_block(OVERLAY.read_text(), "  backend:"))

    @unittest.skipUnless(have_compose(), "docker compose CLI absent; CI has it")
    def test_it_renders_exactly_as_base_plus_overlay(self):
        want, got = (compose_json(*files, profile="commission") for files in ((BASE, OVERLAY), (self.COMBINED,)))
        for doc in (want, got):
            doc.pop("name", None)
        self.assertEqual(got, want)


class DeskCapitalAndLimits(unittest.TestCase):
    """The move to this server once dropped these settings, so a real 2% loss read as 10% and stopped the desk."""
    FILES = (OVERLAY, ROOT / "docker-compose.coolify.prod-private-combined.yml")
    KEYS = ("STARTING_CAPITAL", "TRADING_CAPITAL_", "EQUITY_MAX_POSITION_PCT", "CAPITAL_PRESERVATION_THRESHOLD", "MAX_",
            "PAPER_TRADE_VISIBILITY_MODE", "PAPER_VISIBILITY_", "CRYPTO_ENABLED", "ZERO_DTE_RECORDER_ENABLED")

    def env(self, path):
        pairs = re.findall(r'(?m)^      ([A-Z_]+): "(.*)"', path.read_text())
        found = {k: v for k, v in pairs if k.startswith(self.KEYS)}
        self.assertGreater(len(found), 10, path.name)  # the scan really read something
        return found

    def test_both_files_agree(self):
        self.assertEqual(*(self.env(p) for p in self.FILES))

    def test_the_application_enforces_the_charter_limits_on_the_desks_own_capital(self):
        from app.core.config import Settings
        env = {k.lower(): v for k, v in self.env(OVERLAY).items()}
        self.assertLessEqual(set(env), set(Settings.model_fields))  # a misspelled name would be ignored silently
        env["trading_capital_anchor"] = "200000"
        s = Settings(_env_file=None, ibkr_trading_mode="paper", **env)
        self.assertFalse(s.paper_visibility_active)
        self.assertEqual(s.starting_capital, s.effective_trading_capital_base)
        self.assertEqual((s.effective_max_daily_loss_pct, s.effective_max_weekly_loss_pct, s.effective_max_monthly_loss_pct),
                         (0.05, 0.10, 0.20))
        self.assertEqual((s.effective_max_drawdown_pct, s.effective_max_consecutive_losses, s.effective_max_trades_per_day),
                         (0.20, 5, 10))

    def test_the_backend_keeps_the_client_id_that_owns_the_resting_orders(self):
        for path in self.FILES:
            self.assertEqual(re.findall(r"(?m)^      IBKR_CLIENT_ID: (.*)$", path.read_text()), ['"2"'], path.name)

    def test_private_values_are_never_in_the_files(self):
        for path in self.FILES:
            text = path.read_text()
            self.assertRegex(text, r'TRADING_CAPITAL_ANCHOR: "\$\{PROD_TRADING_CAPITAL_ANCHOR:\?')
            self.assertRegex(text, r'KILL_SWITCH_RESET_CODE: "\$\{PROD_KILL_SWITCH_RESET_CODE:-\}"')
            self.assertIn('OPERATOR_ORGANIZATION_ID: "${PROD_OPERATOR_ORGANIZATION_ID:-}"', text)


class IsolatedGateway(unittest.TestCase):
    def test_names_match_the_startup_gate(self):
        text = ISOLATED.read_text()
        self.assertIn(f"container_name: {gate.GATEWAY_NAME}", text)
        self.assertIn(f"container_name: {gate.HOLDER_NAME}", text)
        self.assertEqual(gate.compose_pin(ISOLATED), gate.compose_pin(LOCKED))
        self.assertTrue(gate.compose_pin(ISOLATED))

    def test_startup_lock_is_identical_to_the_locked_candidate(self):
        locked = command_block(LOCKED.read_text(), "  ibkr-gateway:")
        isolated = command_block(ISOLATED.read_text(), "  ibkr-gateway:")
        self.assertEqual(isolated, locked)
        for text in (ISOLATED.read_text(),):
            self.assertIn("exit 1", isolated)
            self.assertNotIn("exec /home/ibgateway/scripts/run.sh", text)
            self.assertIn("OPS4_HANDOVER_APPROVED: \"${OPS4_HANDOVER_APPROVED:-no}\"", text)

    def test_gateway_has_no_network_of_its_own(self):
        text = ISOLATED.read_text()
        self.assertIn('network_mode: "service:ibkr-namespace-holder"', text)
        self.assertRegex(text, r"(?m)^    depends_on:\n      ibkr-namespace-holder:\n        condition: service_healthy")
        gateway_block = re.search(r"(?ms)^  ibkr-gateway:\n(.*?)(?=^  \S|^\S|\Z)", text)
        self.assertIsNotNone(gateway_block)
        self.assertIn("network_mode", gateway_block.group(1))  # the match really is the gateway block
        for key in ("ports", "networks", "expose", "dns", "sysctls", "extra_hosts", "privileged", "cap_add", "devices",
                    "pid", "ipc", "userns_mode"):
            self.assertNotRegex(gateway_block.group(1), rf"(?m)^    {key}:", key)

    def test_holder_is_idle_unprivileged_and_the_only_network_owner(self):
        text = ISOLATED.read_text()
        holder = re.search(r"(?ms)^  ibkr-namespace-holder:\n(.*?)(?=^  ibkr-gateway:|^networks:)", text).group(1)
        for needle in ('restart: "no"', 'entrypoint: ["/bin/sh", "-c"]', 'command: ["exec sleep 2147483647"]',
                       'user: "65534:65534"', "read_only: true", "cap_drop: [ALL]", "no-new-privileges:true",
                       "dns: [127.0.0.1]", "net.ipv6.conf.all.disable_ipv6", "healthcheck:", "pids_limit"):
            self.assertIn(needle, holder)
        self.assertRegex(holder, r'ipv4_address: "\$\{PRIVATE_GATEWAY_IP:\?')
        for key in ("ports", "volumes", "privileged", "cap_add", "network_mode", "secrets", "devices", "pid", "ipc"):
            self.assertNotRegex(holder, rf"(?m)^    {key}:", key)
        self.assertNotIn("docker.sock", holder)
        self.assertIn("gateway_egress", holder)

    @unittest.skipUnless(have_compose(), "docker compose CLI absent; CI has it")
    def test_rendered_isolated_topology(self):
        d = compose_json(ISOLATED, profile="paper-handover")
        gw, holder = d["services"]["ibkr-gateway"], d["services"]["ibkr-namespace-holder"]
        self.assertEqual(gw["network_mode"], "service:ibkr-namespace-holder")
        for key in ("networks", "ports", "expose", "dns", "sysctls"):
            self.assertNotIn(key, gw)
        self.assertEqual(set(holder["networks"]), {"broker", "gateway_egress"})
        self.assertEqual(holder["networks"]["broker"]["ipv4_address"], "10.45.0.3")
        self.assertEqual(holder["cap_drop"], ["ALL"])
        self.assertEqual(holder["restart"], "no")
        self.assertEqual(gw["restart"], "no")
        self.assertNotIn("volumes", holder)
        self.assertEqual({n for n, v in d["networks"].items() if v.get("external")}, {"broker", "gateway_egress"})

    def test_known_conflict_with_the_gate_is_recorded_not_hidden(self):
        # The gateway's password secret renders as a file bind mount; the gate rejects binds for the gateway
        # (_check_mounts strict). Until that is resolved by a reviewed gate change, the gate cannot pass: it is documented.
        design = (ROOT / "deploy/contabo/PRIVATE_PATH_DESIGN.md").read_text()
        self.assertIn("password secret", design)
        self.assertIn("bind", design)


if __name__ == "__main__":
    unittest.main()
