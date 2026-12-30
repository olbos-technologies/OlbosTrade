"""Signed in is not enough: every route is the operator's unless it is on the reviewed customer list.

These run against the real application with every route it registers. `is_operator` is replaced here; test_access_pg.py checks the real one.
"""
from __future__ import annotations

import re

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import app.api.access as access
import app.api.auth_deps as auth_deps
import app.main as main
from app.api.access import CUSTOMER_ROUTES, STOP_ROUTES, TRADE_IDEA_ROUTES, customer_state
from app.api.auth_deps import is_public_path
from app.core.config import settings
from test_auth_route_coverage import _walk

KEY = "operator-key"


def _routes():
    """(method, path template) of everything registered, WebSockets included."""
    def walk(routes, prefix=""):
        for r in routes:
            child = getattr(r, "original_router", None)
            if child is not None:
                yield from walk(child.routes, prefix + getattr(getattr(r, "include_context", None), "prefix", ""))
            elif getattr(r, "path", None) is not None and (prefix + r.path).startswith(("/api", "/health")):
                for method in (getattr(r, "methods", None) or {"WS"}) - {"HEAD"}:
                    yield method, prefix + r.path
    found = sorted(set(walk(main.app.routes)))
    assert len(found) > 150 and {p for _m, p in found} == {p for p in _walk(main.app.routes) if p.startswith(("/api", "/health"))}
    return found


def _example(path):
    return re.sub(r"\{[^}]+\}", "11111111-1111-4111-8111-111111111111", path)


CLOSED = [(m, p) for m, p in _routes() if f"{m} {p}" not in CUSTOMER_ROUTES and not is_public_path(p)]


@pytest.fixture
def signed_in(monkeypatch):
    who = {"operator": False}

    async def user(conn):
        return {"id": "u", "email": "someone@example.test", "tier": "elite"}

    async def operator(user_id):
        return who["operator"]
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "secret_key", KEY)
    monkeypatch.setattr(auth_deps, "load_session_user", user)
    monkeypatch.setattr(access, "is_operator", operator)
    return who


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


def test_the_lists_name_only_routes_that_exist():
    registered = {f"{m} {p}" for m, p in _routes()}
    assert CUSTOMER_ROUTES <= registered, CUSTOMER_ROUTES - registered
    assert STOP_ROUTES <= registered and not STOP_ROUTES & CUSTOMER_ROUTES


def test_no_customer_pattern_also_covers_a_closed_route():
    """`GET /api/journal/{entry_id}` must not open a future `GET /api/journal/secret`."""
    assert [r for r in CLOSED if customer_state(r[0], _example(r[1]), "elite")] == []


def test_nothing_about_the_account_or_that_changes_anything_shared_is_on_the_list():
    allowed_changes = ("/api/auth/", "/api/journal/")
    for route in CUSTOMER_ROUTES:
        method, path = route.split(" ")
        assert method == "GET" or path.startswith(allowed_changes), route
        assert not path.startswith(("/api/risk", "/api/trade-desk", "/api/admin", "/api/guardrails", "/api/portfolio", "/api/mode", "/api/rotation",
                                    "/api/dashboard", "/api/notifications", "/api/alerts")), route


def test_customers_get_research_and_not_trade_ideas_or_a_broker():
    """The owner's decision of 30 Dec 2026. A route leaves TRADE_IDEA_ROUTES, or a broker route opens, only on a new decision by the owner."""
    registered = {f"{m} {p}" for m, p in _routes()}
    assert TRADE_IDEA_ROUTES <= registered, TRADE_IDEA_ROUTES - registered
    assert {"GET /api/signals/calendar", "GET /api/options-flow/recommendations", "GET /api/income-matrix", "GET /api/chart/scanner"} <= TRADE_IDEA_ROUTES
    assert not TRADE_IDEA_ROUTES & CUSTOMER_ROUTES
    words = ("signal", "recommend", "scan", "setup", "forecast", "bias", "confirm", "/brokers", "/options/", "order", "execut", "copilot", "strategy", "alpha-edge")
    own_results = {"GET /api/analytics/signal-score-impact"}                    # how the caller's own closed trades did, by score
    assert [r for r in sorted(CUSTOMER_ROUTES - own_results) if any(w in r.lower() for w in words)] == []


@pytest.mark.asyncio
async def test_the_operator_still_reaches_what_customers_lost(signed_in, monkeypatch):
    """Reaches the handler; what it answers with no database or market data is not this test's business."""
    signed_in["operator"] = True
    async with _client() as client:
        for path in ("/api/crypto/watchlist", "/api/symphony/examples"):
            assert (await client.get(path)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, {"X-Api-Key": KEY}], ids=["no key", "with the operator key"])
async def test_a_customer_is_refused_on_every_other_route_before_its_handler_runs(signed_in, headers):
    assert len(CLOSED) > 100
    wrong = []
    async with _client() as client:
        for method, path in CLOSED:
            if method == "WS" or (headers and f"{method} {path}" in STOP_ROUTES):
                continue
            reply = await client.request(method, _example(path), headers=headers, json={} if method != "GET" else None)
            if reply.status_code != 403 or "operator" not in reply.text:
                wrong.append((method, path, reply.status_code))
    assert wrong == []


def test_a_customer_is_refused_on_the_websocket(signed_in):
    with pytest.raises(WebSocketDisconnect) as closed:
        with TestClient(main.app).websocket_connect("/api/ibkr/live"):
            pass
    assert closed.value.code == 1008


@pytest.mark.asyncio
@pytest.mark.parametrize("operator,key,halted", [(False, None, False), (False, "wrong", False), (False, KEY, True), (True, None, True)])
async def test_the_emergency_stop_takes_the_operator_or_the_key(signed_in, monkeypatch, operator, key, halted):
    from app.services.kill_switch import kill_switch_service
    calls = []

    async def engage(reason="", **_kw):
        calls.append(reason)
        return {"errors": []}
    monkeypatch.setattr(kill_switch_service, "engage", engage)
    monkeypatch.setattr(kill_switch_service, "_engaged", False)
    signed_in["operator"] = operator
    async with _client() as client:
        reply = await client.post("/api/risk/kill-switch/engage", headers={"X-Api-Key": key} if key else {})
    assert (bool(calls), reply.status_code != 403) == (halted, halted)


@pytest.mark.asyncio
async def test_a_valid_key_stops_without_any_ownership_lookup(signed_in, monkeypatch):
    from app.services.kill_switch import kill_switch_service

    async def lookup(_user_id):
        raise AssertionError("a stop must not wait for this")

    async def engage(reason="", **_kw):
        return {"errors": []}
    monkeypatch.setattr(access, "is_operator", lookup)
    monkeypatch.setattr(kill_switch_service, "engage", engage)
    monkeypatch.setattr(kill_switch_service, "_engaged", False)
    async with _client() as client:
        assert (await client.post("/api/risk/kill-switch/engage", headers={"X-Api-Key": KEY})).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("path,body", [("/api/trade-desk/kill-switch", {"engaged": False, "authorization_code": "code"}),
                                       ("/api/risk/kill-switch/reset", {"authorization_code": "code"})])
async def test_starting_again_needs_the_operator_even_with_the_key_and_the_code(signed_in, monkeypatch, path, body):
    from app.services.kill_switch import kill_switch_service
    calls = []

    async def reset(code=""):
        calls.append(code)
        return {"reset": True}
    monkeypatch.setattr(kill_switch_service, "reset", reset)
    async with _client() as client:
        assert (await client.post(path, json=body, headers={"X-Api-Key": KEY})).status_code == 403 and calls == []
        signed_in["operator"] = True
        assert (await client.post(path, json=body)).status_code == 200 and calls == ["code"]


@pytest.mark.asyncio
async def test_an_empty_server_key_does_not_open_the_stop(signed_in, monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "")
    async with _client() as client:
        assert (await client.post("/api/risk/kill-switch/engage", headers={"X-Api-Key": ""})).status_code == 403


@pytest.mark.asyncio
async def test_the_operator_and_the_customer_each_reach_what_is_theirs(signed_in):
    async with _client() as client:
        assert (await client.get("/api/market/status")).status_code == 200                # a customer route
        assert (await client.get("/api/trade-desk/execution-mode")).status_code == 403
        signed_in["operator"] = True
        assert (await client.get("/api/trade-desk/execution-mode")).status_code == 200


@pytest.mark.asyncio
async def test_nothing_changes_while_sign_in_is_off(signed_in, monkeypatch):
    monkeypatch.setattr(settings, "auth_enabled", False)
    async with _client() as client:
        assert (await client.get("/api/trade-desk/execution-mode")).status_code == 200


@pytest.mark.parametrize("path", ["/api/market/status/", "/api/journal/a/b", "/api/market/status\n", "/API/MARKET/STATUS", "/api/market/snapshot/"])
def test_only_the_exact_path_is_open(path):
    assert customer_state("GET", path, "elite") is None
    assert customer_state("POST", "/api/market/status", "elite") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("operator", [False, True])
async def test_shared_answers_keep_the_facts_and_drop_the_desk_fields_for_customers(signed_in, monkeypatch, operator):
    import app.api.routes.intel as intel
    import app.api.routes.market_data as market_data
    signed_in["operator"] = operator

    async def gather(_providers, kind, _symbol, _limit):
        return [{"as_of": "2026-12-30T00:00:00Z", "payload": {"title": "Company halts trading after fraud probe"}}] if kind == "fetch_news" else []
    monkeypatch.setattr(intel, "_gather", gather)
    monkeypatch.setattr(market_data, "_regime", lambda: {"regime": "crisis", "vix": 40.0, "description": "no new positions", "equity_allowed": False,
                                                         "options_strategies": ["bull_put_spread"], "options_size_multiplier": 0.5})
    async with _client() as client:
        regime = (await client.get("/api/market/regime")).json()
        item = (await client.get("/api/intel/classify/ABC")).json()["items"][0]["classification"]
    assert regime["regime"] == "crisis" and regime["vix"] == 40.0 and item["category"]
    desk_only = {"description", "equity_allowed", "options_strategies", "options_size_multiplier"} & set(regime) | {"risk_action", "strategy_impact"} & set(item)
    assert len(desk_only) == (6 if operator else 0), desk_only
