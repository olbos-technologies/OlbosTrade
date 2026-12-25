"""The Contabo dashboard app (docker-compose.coolify.dashboard.yml): the one public route, kept apart from the backend and the broker."""
from __future__ import annotations

import ipaddress
import json
import os
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
FILE = ROOT / "docker-compose.coolify.dashboard.yml"
ENV = {"DASH_LOGIN": "basic", "DASH_USER": "u", "DASH_PASS": "p", "DASH_PROXY_SECRET": "s", "DASH_HOST": "trade.example.test", "DASH_APP_NETWORK": "app_isolated",
       "PATH": os.environ.get("PATH", "")}
TEXT = FILE.read_text()
KEYS = "\n".join(ln for ln in TEXT.splitlines() if not ln.lstrip().startswith("#"))


def render(env):
    if not shutil.which("docker"):
        pytest.skip("docker is not installed")
    return subprocess.run(["docker", "compose", "-f", str(FILE), "config", "--format", "json"], capture_output=True, text=True, env=env, timeout=60)


def test_it_is_only_the_dashboard_and_reaches_nothing_it_should_not():
    assert re.findall(r"(?m)^  ([a-z]+):$", KEYS.split("\nnetworks:")[0]) == ["dashboard"]
    for key in ("ports", "volumes", "secrets", "privileged", "cap_add", "network_mode", "extra_hosts", "env_file", "depends_on"):
        assert not re.search(rf"(?m)^\s+{key}:", KEYS), key
    for word in ("olbostrade_contabo", "docker.sock", "PROD_DB_PASSWORD", "PROD_OPERATOR_KEY", "SECRET_KEY", "IBKR", "ALPACA", "BROKER"):
        assert word not in KEYS, word
    assert "networks: [app, proxy]" in KEYS and "context: ./frontend" in KEYS


def test_plain_http_only_redirects_and_no_label_looks_like_the_gateway():
    labels = re.findall(r"(?m)^      - (traefik\S.*)$", KEYS)
    assert "traefik.http.routers.olbostrade-dashboard-http.middlewares=olbostrade-dashboard-https" in labels
    assert "traefik.http.middlewares.olbostrade-dashboard-https.redirectscheme.scheme=https" in labels
    assert [x for x in labels if x.endswith(".entrypoints=http")] == ["traefik.http.routers.olbostrade-dashboard-http.entrypoints=http"]
    assert not re.search(r"gateway|ibkr", "\n".join(labels), re.I)              # the startup audit treats such a container as the Gateway


@pytest.mark.parametrize("missing", ["DASH_LOGIN", "DASH_PROXY_SECRET", "DASH_HOST", "DASH_APP_NETWORK"])
def test_it_refuses_to_render_without_each_required_setting(missing):
    assert re.search(rf"\$\{{{missing}:\?", TEXT)                               # holds without docker too
    assert render({k: v for k, v in ENV.items() if k != missing}).returncode != 0
    assert render({**ENV, missing: ""}).returncode != 0


@pytest.mark.parametrize("env,served,popup", [
    (dict(DASH_LOGIN="basic", DASH_USER="u", DASH_PASS="p"), True, True), (dict(DASH_LOGIN="cloudflare", DASH_USER="u", DASH_PASS="p"), True, False),
    (dict(DASH_LOGIN="cloudflare"), True, False), (dict(DASH_LOGIN="basic", DASH_USER="u", DASH_PASS=""), False, False),
    (dict(DASH_LOGIN="basic", DASH_USER="", DASH_PASS="p"), False, False), (dict(DASH_LOGIN="off", DASH_USER="u", DASH_PASS="p"), False, False)])
def test_the_site_is_never_served_without_a_deliberate_choice_of_lock(tmp_path, env, served, popup):
    image = re.search(r'ENTRYPOINT \["([^"]+)"\]', (ROOT / "frontend/Dockerfile").read_text())[1]
    body = "\n".join(ln[8:] for ln in KEYS.split("command:\n      - |\n")[1].split("    networks:")[0].splitlines()).replace("$$", "$")
    assert body.rstrip().endswith("exec " + image)
    start = tmp_path / "start.sh"
    start.write_text('#!/bin/sh\necho "served user=${DASH_USER:-} pass=${DASH_PASS:-}"\n')
    start.chmod(0o755)
    done = subprocess.run(["/bin/sh", "-ec", body.replace(image, str(start))], capture_output=True, text=True, timeout=5,
                          env={"PATH": os.defpath, "DASH_USER": "", "DASH_PASS": "", **env})
    assert (done.returncode == 0 and "served" in done.stdout) is served
    assert ("user=u pass=p" in done.stdout) is popup


def test_only_cloudflare_addresses_reach_the_site():
    labels = re.findall(r'(?m)^      - "?(traefik\S.*?)"?$', KEYS)
    assert "traefik.http.routers.olbostrade-dashboard.middlewares=olbostrade-dashboard-cloudflare" in labels
    ranges, = (x.split("=", 1)[1].split(",") for x in labels if ".olbostrade-dashboard-cloudflare.ipallowlist.sourcerange=" in x)
    nets = [ipaddress.ip_network(x) for x in ranges]
    assert len(nets) == len(set(nets)) == 15 and all(n.is_global and 12 <= n.prefixlen <= 22 for n in nets)


def test_coolify_accepts_the_network_names():
    """Coolify 4.7.13 loads the file only if the text after `:?` in a network name is letters, digits, space or _ . , : ! - (an
    apostrophe there stopped the first deployment on 25 Dec 2026)."""
    names = re.findall(r'(?m)^    name: "?(.*?)"?$', TEXT)
    assert len(names) == 2
    for name in names:
        variable = re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*:\?([^}]*)\}", name)
        assert re.fullmatch(r"[A-Za-z0-9 _.,:!-]*", variable[1]) if variable else re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name)


def test_it_renders_one_service_on_exactly_the_app_and_proxy_networks():
    out = render(ENV)
    assert out.returncode == 0, out.stderr
    doc = json.loads(out.stdout)
    assert set(doc["services"]) == {"dashboard"} and set(doc["services"]["dashboard"]["networks"]) == {"app", "proxy"}
    assert {k: (v["name"], v["external"]) for k, v in doc["networks"].items()} == {"app": ("app_isolated", True), "proxy": ("coolify", True)}
