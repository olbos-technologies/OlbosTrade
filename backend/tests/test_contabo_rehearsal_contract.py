"""Offline tests. No Docker, secrets or broker required."""
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[2]
MODULE = runpy.run_path(str(ROOT / "deploy/contabo/render_rehearsal.py"))
SOURCE = MODULE["SOURCE"].read_bytes()


class RehearsalContract(unittest.TestCase):
    def test_source_change_requires_review(self):
        with self.assertRaises(ValueError):
            MODULE["render"](SOURCE.replace(b'internal: true', b'internal: false'))

    def test_disposable_storage_and_credentials(self):
        text = MODULE["render"](SOURCE)
        for forbidden in ("production_", "PROD_", "external:", "olbostrade_contabo_", "ports:"):
            self.assertNotIn(forbidden, text)
        for required in ("rehearsal_pgdata:/var/lib/postgresql/data",
                         "rehearsal_models:/app/ml/model_registry:ro",
                         "REHEARSAL_DB_PASSWORD:?", "REHEARSAL_DASH_PASS:?",
                         'test -z "$$contents" || exit 1'):
            self.assertIn(required, text)
        self.assertLess(text.index("ls -A"), text.index("exec docker-entrypoint.sh"))

    def test_offline_guards(self):
        text = MODULE["render"](SOURCE)
        for value in ("image: postgres:16-alpine@sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585",
                      'EXECUTION_ENABLED: "false"', 'AUTH_ENABLED: "true"',
                      'IBKR_HOST: "127.0.0.1"', 'IBKR_PORT: "1"',
                      'BROKER_ENCRYPTION_KEY: ""', "internal: true",
                      'REHEARSAL_COMMISSION_APPROVED:-no',
                      'test "$$REHEARSAL_COMMISSION_APPROVED" = yes'):
            self.assertIn(value, text)
        self.assertEqual(text.count("profiles: [commission]"), 2)
        self.assertEqual(text.count("/proc/net/ipv6_route"), 2)
        self.assertEqual(text.count("/proc/net/route"), 2)
