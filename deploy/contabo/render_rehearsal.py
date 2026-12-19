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
EXPECTED = "70cb82250b5ad0f00e3d0b6336d7e7e0bdecab1558ee387b97e521e6f934eed1"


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
    # R1: the production candidate reads the host's /etc/olbos marker directory. The disposable rehearsal must not depend on
    # (or touch) the host's /etc, so both the mount and the variable that names it are removed here. Writes stay pinned
    # off ("false") in the rehearsal exactly as in production, so removing the marker check cannot enable anything.
    if services.count("BROKER_WRITES_HOST_MARKER_DIR") != 1 or services.count("/host-olbos") != 2:
        raise ValueError("Unexpected R1 marker mount; review isolation before rendering")
    services = "\n".join(
        ln for ln in services.split("\n") if "BROKER_WRITES_HOST_MARKER_DIR" not in ln)
    start = services.index("      - type: bind\n        source: /etc/olbos")
    end = services.index("          create_host_path: false\n", start) + len("          create_host_path: false\n")
    services = services[:start] + services[end:]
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
