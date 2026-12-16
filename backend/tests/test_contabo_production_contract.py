"""Static deployment contract; runtime network tests remain mandatory."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class ProductionCandidateContract(unittest.TestCase):
    def test_production_is_offline_and_gated(self):
        text = (ROOT / "docker-compose.coolify.prod.yml").read_text()
        for value in ('EXECUTION_ENABLED: "false"', 'AUTH_ENABLED: "true"',
                      'IBKR_HOST: "127.0.0.1"', 'IBKR_PORT: "1"',
                      'BROKER_ENCRYPTION_KEY: ""', 'ALPACA_API_KEY: ""',
                      'ALPACA_SECRET_KEY: ""', 'PROD_COMMISSION_APPROVED:-no',
                      'test "$$PROD_COMMISSION_APPROVED" = yes',
                      'production_models:/app/ml/model_registry:ro',
                      'name: olbostrade_contabo_prod_pgdata',
                      'name: olbostrade_contabo_prod_models',
                      'internal: true', '--workers 1'):
            self.assertIn(value, text)
        self.assertEqual(text.count("profiles: [commission]"), 2)
        self.assertEqual(text.count("external: true"), 2)  # volumes only
        self.assertNotRegex(text, r"(?m)^    (ports|env_file|privileged|network_mode|labels):")
        self.assertNotRegex(text, r"(?m)^  (ib-gateway|ibkr-gateway|caddy|ingress):")
        self.assertNotIn("docker.sock", text)

    def test_both_private_services_check_interfaces(self):
        for filename in ("docker-compose.coolify.yml", "docker-compose.coolify.prod.yml"):
            text = (ROOT / filename).read_text()
            self.assertEqual(text.count('test "$$#" -eq 2'), 2)
            self.assertEqual(text.count("/proc/net/route"), 2)
            self.assertEqual(text.count("/proc/net/ipv6_route"), 2)
            self.assertIn("exec docker-entrypoint.sh postgres", text)
