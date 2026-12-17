"""Render an offline OPS-3 rehearsal from the reviewed production candidate.

Run from the pinned checkout: python3 deploy/contabo/render_rehearsal.py
Redirect stdout to a NEW Compose file at repository root. Use it alone in a
new, uniquely named Compose project. Never overlay an existing stack. Use
fresh REHEARSAL_* values only. Do not import any database or session.
"""
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "docker-compose.coolify.prod.yml"
EXPECTED = "2e87d66c319345e39bc21b3e080556d4ae263bc457c6a3fd84c7e397a5f63e40"


def render(source: bytes) -> str:
    if hashlib.sha256(source).hexdigest() != EXPECTED:
        raise ValueError("Production Compose changed; review isolation before rendering")
    services, volumes = source.decode().split("\nvolumes:\n")
    if volumes.count("external: true") != 2:
        raise ValueError("Unexpected production volumes")
    # Scope both mounts to the disposable project. Never interpolate PROD_*.
    services = services[services.index("services:"):]
    services = services.replace("PROD_", "REHEARSAL_").replace("production_", "rehearsal_")
    services = services.replace("production-only", "disposable").replace("production dashboard", "disposable dashboard")
    # Refuse any previously initialized PGDATA, including a reused rehearsal.
    services = services.replace(
        "        exec docker-entrypoint.sh postgres",
        '        contents=$$(ls -A /var/lib/postgresql/data) || exit 1\n'
        '        test -z "$$contents" || exit 1\n'
        '        exec docker-entrypoint.sh postgres',
    )
    return ("# Disposable rehearsal only. Never merge with another Compose file.\n"
            + services + "\nvolumes:\n  rehearsal_pgdata: {}\n  rehearsal_models: {}\n")


if __name__ == "__main__":
    sys.stdout.write(render(SOURCE.read_bytes()))
