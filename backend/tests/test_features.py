"""Plan, approval and ownership are three separate gates. These cover the first two; test_access.py and the *_isolation tests cover the third."""
from __future__ import annotations

import importlib
from dataclasses import replace

import httpx
import pytest

import app.api.access as access
import app.api.auth_deps as auth_deps
import app.main as main
import app.services.features as features
from app.core.config import settings
from app.services.features import APPROVED, FEATURES, LATER, OPEN, states
from test_access import _example, _routes

BY_KEY = {f.key: f for f in FEATURES}


def test_nothing_that_needs_approval_is_approved():
    """Changing this is the owner's decision after legal and brokerage approval. Update the list here in the same change."""
    assert APPROVED == frozenset()
    assert {f.key for f in FEATURES if f.needs_approval} == {"daily_signals", "live_signals", "scanners", "forecasts", "broker", "manual_trading",
                                                             "copilot", "autopilot", "multi_broker"}


def test_the_catalogue_is_consistent():
    registered = {f"{m} {p}" for m, p in _routes()}
    listed = [r for f in FEATURES for r in f.routes]
    assert len(BY_KEY) == len(FEATURES) and len(listed) == len(set(listed)), "a key or a route is listed twice"
    assert set(listed) <= registered, set(listed) - registered
    held = {r for f in FEATURES if f.needs_approval for r in f.routes}
    assert access.TRADE_IDEA_ROUTES & set(listed) <= held and {r for r in listed if "/api/brokers" in r} <= held


def test_each_plan_opens_more_than_the_one_below_and_never_an_unapproved_feature():
    opened = {tier: {k for k, v in states(tier).items() if v == OPEN} for tier in ("free", "pro", "elite")}
    assert opened["free"] == {"account", "market_overview", "charts", "news", "journal"}
    assert opened["pro"] == opened["free"] | {"performance", "unusual_options"}
    assert opened["elite"] == opened["pro"]                              # everything Elite adds is still waiting
    assert states("free")["performance"] == "pro" and states("elite")["broker"] == LATER == states("elite")["backtesting"]


@pytest.mark.parametrize("tier", [None, "", "Elite", "platinum", "elite "])
def test_a_plan_we_do_not_know_is_free(tier):
    assert states(tier) == states("free")


@pytest.fixture
def signed_in(monkeypatch):
    who = {"operator": False, "tier": "free"}

    async def user(conn):
        return {"id": "u", "email": "someone@example.test", "tier": who["tier"]}

    async def operator(_user_id):
        return who["operator"]
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "secret_key", "operator-key")
    monkeypatch.setattr(auth_deps, "load_session_user", user)
    monkeypatch.setattr(access, "is_operator", operator)
    return who


async def _refused(who, tier, feature):
    """The reason each of the feature's routes gives a customer on this plan, or None where the handler was reached."""
    who["tier"] = tier
    out = set()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        for route in feature.routes:
            method, path = route.split(" ")
            reply = await client.request(method, _example(path), headers={"X-Api-Key": "operator-key"}, json={} if method != "GET" else None)
            assert reply.status_code == 403, (route, reply.status_code)
            out.add(reply.json()["detail"])
    return out


@pytest.mark.asyncio
async def test_a_plan_that_does_not_include_a_feature_is_told_which_one_does(signed_in):
    for key in ("performance", "unusual_options"):
        assert await _refused(signed_in, "free", BY_KEY[key]) == {"This needs the Pro plan."}


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["free", "pro", "elite"])
async def test_no_plan_and_no_operator_key_opens_what_is_not_approved(signed_in, tier):
    for feature in FEATURES:
        if feature.needs_approval and feature.routes:
            assert await _refused(signed_in, tier, feature) == {access.REFUSED}


def test_approval_opens_only_that_feature_only_on_its_plan_and_never_one_that_is_not_built(monkeypatch):
    monkeypatch.setattr(features, "APPROVED", frozenset({"broker", "copilot", "live_signals"}))
    assert [states(t)["broker"] for t in ("free", "pro", "elite")] == ["elite", "elite", OPEN]
    assert states("elite")["copilot"] == states("elite")["live_signals"] == LATER                   # no customer version exists
    assert states("elite")["scanners"] == states("elite")["daily_signals"] == LATER


def test_the_route_check_follows_the_catalogue(monkeypatch):
    monkeypatch.setattr(features, "APPROVED", frozenset({"daily_signals"}))
    try:
        fresh = importlib.reload(access)
        assert fresh.customer_state("GET", "/api/signals/calendar", "free") == OPEN
        assert fresh.customer_state("GET", "/api/chart/scanner", "elite") is None
        assert fresh.customer_state("GET", "/api/options-flow", "free") == "pro"
    finally:
        monkeypatch.undo()
        importlib.reload(access)


def test_the_plan_a_feature_needs_is_a_plan_that_exists():
    with pytest.raises(KeyError):
        features.state(replace(BY_KEY["charts"], plan="gold"), "free")
    for feature in FEATURES:
        features.state(feature, "free")
