"""Static contract for the isolated staging deployment; no Docker required."""
from pathlib import Path
import re
import unittest


class CoolifyStagingContract(unittest.TestCase):
    def test_isolation(self):
        text = (Path(__file__).resolve().parents[2] / "docker-compose.coolify.yml").read_text()
        services = text.split("\nnetworks:\n", 1)[0]
        blocks = dict(re.findall(r"^  ([a-z][a-z_]*):\n(.*?)(?=^  [a-z][a-z_]*:\n|\Z)", services, re.M | re.S))
        self.assertEqual(set(blocks), {"backend", "frontend", "db"})
        for block in blocks.values():
            self.assertNotRegex(block, r"(?m)^    (ports|env_file|privileged|network_mode|container_name):")
        self.assertIn("networks:\n      isolated:\n        aliases: [olbostrade-backend]", blocks["backend"])
        self.assertIn("networks: [isolated]", blocks["db"])
        self.assertIn("networks: [isolated, ingress]", blocks["frontend"])
        self.assertIn("  isolated:\n    internal: true", text)
        self.assertIn('EXECUTION_ENABLED: "false"', blocks["backend"])
        self.assertIn('IBKR_HOST: "127.0.0.1"', blocks["backend"])
        for field in ("BROKER_ENCRYPTION_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ALPACA_OAUTH_CLIENT_SECRET", "SENDGRID_API_KEY"):
            self.assertIn(f'{field}: ""', blocks["backend"])
        self.assertIn('AUTH_ENABLED: "true"', blocks["backend"])
        self.assertIn('SECRET_KEY: "${STAGING_OPERATOR_KEY:?', blocks["backend"])
        self.assertIn("POSTGRES_DB: olbostrade_staging", blocks["db"])
        self.assertIn("staging_pgdata:/var/lib/postgresql/data", blocks["db"])
        self.assertIn("python -m alembic upgrade head", blocks["backend"])
        self.assertIn("--workers 1", blocks["backend"])
        self.assertNotIn("olbostrade-backend", blocks["db"])
        entrypoint = Path(__file__).resolve().parents[2] / "frontend" / "docker-entrypoint.sh"
        self.assertIn("proxy_pass http://olbostrade-backend:8000", entrypoint.read_text())
        self.assertIn('expose: ["3000"]', blocks["frontend"])
        self.assertNotIn("docker.sock", text)
        self.assertNotIn("external: true", text)
