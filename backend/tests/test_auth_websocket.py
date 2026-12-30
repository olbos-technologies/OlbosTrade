"""
The app-level auth dependency has to work on WebSocket routes too.

This exists because of a real break found in review. `require_session` was
annotated `Request`; FastAPI supplies a `WebSocket` in a WebSocket scope, so
the dependency was uncallable on /api/ibkr/live and raised TypeError on every
connection attempt — regardless of whether auth was enabled. The frontend
streams live market data over that socket, so the default-off promise ("while
AUTH_ENABLED is false nothing changes") was false.

Nothing caught it: the route coverage test filtered on hasattr(r, "methods"),
which excludes WebSocket routes, and no test drove the socket through the app.
"""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient

import app.core.database as db_mod
from app.api.auth_deps import require_session
from app.core.config import settings
from app.services.auth_service import SESSION_COOKIE_NAME

from test_auth_routes import _FakeSession, _Store  # in-memory database stand-in


@pytest.fixture
def ws_app(monkeypatch):
    store = _Store()
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", lambda: _FakeSession(store))

    app = FastAPI(dependencies=[Depends(require_session)])

    @app.websocket("/api/ibkr/live")
    async def _live(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("live market data")

    return app


def test_websocket_works_while_auth_is_disabled(ws_app, monkeypatch):
    """
    The regression test proper. With AUTH_ENABLED false this must behave
    exactly as it did before auth existed.
    """
    monkeypatch.setattr(settings, "auth_enabled", False)
    with TestClient(ws_app).websocket_connect("/api/ibkr/live") as ws:
        assert ws.receive_text() == "live market data"


def test_websocket_without_a_session_is_refused_not_crashed_on(ws_app, monkeypatch):
    """
    With auth on the socket must be refused — and refused in the WebSocket
    protocol. An HTTPException raised during a handshake is not turned into a
    close frame by Starlette; it surfaces as a server error, which is the
    difference between "denied" and "broken".
    """
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(settings, "auth_enabled", True)
    client = TestClient(ws_app)

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/ibkr/live"):
            pass
    assert exc.value.code == 1008          # policy violation


def test_websocket_with_a_forged_cookie_is_refused(ws_app, monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(settings, "auth_enabled", True)
    client = TestClient(ws_app)
    client.cookies.set(SESSION_COOKIE_NAME, "made-up-token")

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/ibkr/live"):
            pass


def test_actual_ibkr_route_refuses_synthetic_quotes_even_with_session(monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    from app.api.routes import ibkr_live
    import app.api.auth_deps as auth_deps

    async def authenticated_user(conn):
        return {"id": "rehearsal-test", "tier": "admin"}

    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(auth_deps, "load_session_user", authenticated_user)

    async def operator(_user_id):                                # who that is: test_access_pg.py
        return True
    monkeypatch.setattr("app.api.access.is_operator", operator)
    app = FastAPI(dependencies=[Depends(require_session)])
    app.include_router(ibkr_live.router, prefix="/api/ibkr")
    with pytest.raises(WebSocketDisconnect) as exc:
        with TestClient(app).websocket_connect("/api/ibkr/live"):
            pytest.fail("Synthetic stream must never accept a connection")
    assert exc.value.code == 1013


def test_actual_ibkr_route_requires_session(monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    from app.api.routes import ibkr_live

    monkeypatch.setattr(settings, "auth_enabled", True)
    app = FastAPI(dependencies=[Depends(require_session)])
    app.include_router(ibkr_live.router, prefix="/api/ibkr")
    with pytest.raises(WebSocketDisconnect) as exc:
        with TestClient(app).websocket_connect("/api/ibkr/live"):
            pytest.fail("Unauthenticated stream must never accept a connection")
    assert exc.value.code == 1008


@pytest.fixture
def actual_live_api(monkeypatch):
    from app.api.routes import ibkr_live
    import app.api.auth_deps as auth_deps

    async def authenticated_user(conn):
        return {"id": "rehearsal-test", "tier": "admin"} if conn.cookies.get(SESSION_COOKIE_NAME) == "unit-test-session" else None

    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(auth_deps, "load_session_user", authenticated_user)

    async def operator(_user_id):                                # who that is: test_access_pg.py
        return True
    monkeypatch.setattr("app.api.access.is_operator", operator)
    app = FastAPI(dependencies=[Depends(require_session)])
    app.include_router(ibkr_live.router, prefix="/api/ibkr")
    return TestClient(app)


def test_live_status_is_unavailable_not_active(actual_live_api):
    actual_live_api.cookies.set(SESSION_COOKIE_NAME, "unit-test-session")
    response = actual_live_api.get("/api/ibkr/live/status")
    assert response.status_code == 200
    assert response.json() == {
        "available": False,
        "data_source": "unavailable",
        "gateway_session_managed": False,
        "is_paused": None,
        "active_connections": 0,
        "subscriptions": 0,
        "subscription_keys": [],
    }


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_live_controls_refuse_even_with_session_and_do_not_change_status(actual_live_api, action):
    actual_live_api.cookies.set(SESSION_COOKIE_NAME, "unit-test-session")
    before = actual_live_api.get("/api/ibkr/live/status").json()
    result = actual_live_api.post(f"/api/ibkr/live/{action}")
    assert result.status_code == 503
    assert result.json()["detail"] == (
        "Live market data unavailable. This endpoint does not disconnect or manage the IBKR Gateway."
    )
    assert actual_live_api.get("/api/ibkr/live/status").json() == before


@pytest.mark.parametrize("method,path", [
    ("GET", "status"), ("POST", "pause"), ("POST", "resume"),
])
def test_live_http_routes_require_session(actual_live_api, method, path):
    response = actual_live_api.request(method, f"/api/ibkr/live/{path}")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_live_stream_lifecycle_does_not_spawn_simulator():
    from app.api.routes import ibkr_live

    assert not hasattr(ibkr_live, "_live_broker")
    assert not hasattr(ibkr_live, "IBKRLiveDataBroker")
    await ibkr_live.startup_ibkr_live()
    assert (await ibkr_live.get_live_status())["available"] is False
    await ibkr_live.shutdown_ibkr_live()
