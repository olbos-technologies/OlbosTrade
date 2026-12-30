"""
Which signed-in user may call which route. Operator-only unless listed here.

One broker account, one emergency stop, one set of limits and one approval queue sit behind this API, and they are the operator's.
Being signed in says who somebody is, not that any of that is theirs. So a route answers a customer only when it is in CUSTOMER_ROUTES,
and everything else, including a route nobody has thought about yet, answers only the operator.

A route belongs in the list when ALL hold: it cannot return or change anything about the operator's account, orders, limits, queue or
saved work; what it does return is either the same for everybody or filtered to the caller by the server; a page customers can open uses
it; and it does not tell anyone what to trade. Unsure means leave it out.

Customers get research software (owner's decision, 30 Dec 2026). So these stay closed to them: anything that names a trade, a
contract or a strategy to use, an entry, a stop or a target, or that rates a symbol as a setup; connecting a broker; and sending or
approving orders. Opening one of them needs the owner's explicit decision, not only a code review. `TRADE_IDEA_ROUTES` pins the ones that were
open before, so that a test fails if one comes back.

Who the operator is comes from trade_scope.autonomous_scope, the same answer the order path uses: the owner of OPERATOR_ORGANIZATION_ID, or
the only user there is. When that cannot be established nobody is the operator. The operator key is not an identity: it does not open these
routes, so a customer who learned it still could not trade the operator's account. The one exception is stopping: a valid key is enough for
the emergency stop, and is looked at first, so that neither a broken operator setting nor a slow database takes the stop away. Starting
again after a stop always needs the operator (`require_operator`).

Nothing here applies while sign-in is switched off; then there is one user.
"""
from __future__ import annotations

import hmac
import re
from typing import Optional

from starlette.requests import HTTPConnection

from app.core.config import settings
from app.utils.logger import get_logger

logger = get_logger(__name__)

CUSTOMER_ROUTES = frozenset({
    # The caller's own account, sessions, journal and trades. Each handler filters by the caller.
    "GET /api/auth/me", "POST /api/auth/password", "GET /api/auth/sessions", "POST /api/auth/sessions/{session_id}/revoke",
    "GET /api/journal/entries", "POST /api/journal/entry", "GET /api/journal/{entry_id}", "PUT /api/journal/{entry_id}",
    "GET /api/journal/review/monthly/{month}", "GET /api/journal/analytics/mistakes", "GET /api/journal/analytics/rule-breach-impact",
    "GET /api/journal/analytics/tags",
    "GET /api/analytics/by-mode", "GET /api/analytics/mode/{mode_name}", "GET /api/analytics/performance", "GET /api/analytics/signal-score-impact",
    "GET /api/paper-trade/history",
    # The same for everybody: public market information.
    "GET /api/equity/chart/{ticker}",
    "GET /api/intel/calendar", "GET /api/intel/classify/{symbol}", "GET /api/intel/data-quality/{symbol}", "GET /api/intel/filings/{symbol}",
    "GET /api/intel/insider/{symbol}", "GET /api/intel/news/{symbol}", "GET /api/intel/why-moving/{symbol}",
    "GET /api/market/iv-rank/{symbol}", "GET /api/market/regime", "GET /api/market/sector-rotation", "GET /api/market/snapshot/{symbol}",
    "GET /api/market/status", "GET /api/options-flow", "GET /api/options-flow/summary",
})

# Trade ideas, setups and per-symbol calls. Never for customers.
TRADE_IDEA_ROUTES = frozenset({
    "GET /api/signals/calendar", "GET /api/options-flow/recommendations", "GET /api/income-matrix",
    "GET /api/equity/signals", "GET /api/options/signals", "GET /api/crypto/signals", "GET /api/crypto/watchlist",
    "GET /api/chart/scanner", "GET /api/chart/confirmation/{symbol}", "GET /api/chart/bias/{symbol}", "GET /api/chart/alignment/{symbol}",
    "GET /api/chart/structure/{symbol}", "GET /api/forecasts/symbols/{symbol}", "GET /api/symphony/examples",
})

REFUSED = "This is only available to the operator of this account."
STOP_ROUTES = frozenset({"POST /api/risk/kill-switch/engage", "POST /api/risk/kill-switch/trigger", "POST /api/trade-desk/kill-switch"})


def _pattern(route: str) -> re.Pattern:
    """`{name}` is one path segment, as Starlette matches it."""
    return re.compile("".join("[^/]+" if part.startswith("{") else re.escape(part) for part in re.split(r"(\{[^}]+\})", route)))


_CUSTOMER = tuple(_pattern(r) for r in sorted(CUSTOMER_ROUTES))


def customer_may_call(method: str, path: str) -> bool:
    line = f"{method} {path}"
    return any(p.fullmatch(line) for p in _CUSTOMER)


async def operator_status(user_id: object) -> Optional[bool]:
    """Whether this user owns the desk, or None when that cannot be established."""
    import uuid

    from sqlalchemy import select

    from app.core.database import AsyncSessionLocal
    from app.models.organization import Organization
    from app.services.trade_scope import AmbiguousOwner, autonomous_scope

    try:
        async with AsyncSessionLocal() as db:
            operator = await autonomous_scope(db)
            if operator is None:
                return None
            owned = (await db.execute(
                select(Organization.id).where(Organization.personal_for_user_id == uuid.UUID(str(user_id)))
            )).scalars().all()
            return operator in owned
    except AmbiguousOwner as exc:
        logger.error("No operator can be established, so operator routes are closed: %s", exc)
    except Exception as exc:                                    # noqa: BLE001 - an unreadable answer is not a yes
        logger.error("Operator check failed, so the route is closed: %s", type(exc).__name__)
    return None


async def is_operator(user_id: object) -> bool:
    """For access: anything that cannot be established is no."""
    return await operator_status(user_id) is True


def _has_operator_key(conn: HTTPConnection) -> bool:
    given = conn.headers.get("x-api-key", "")
    return bool(settings.secret_key) and hmac.compare_digest(given.encode(), settings.secret_key.encode())


async def refusal(conn: HTTPConnection, user: dict) -> Optional[str]:
    """Why this signed-in user may not make this call, or None when they may."""
    method = "WS" if conn.scope.get("type") == "websocket" else conn.scope.get("method", "")
    path = conn.scope.get("path", "")                          # what the router matched, not a re-encoded URL
    if f"{method} {path}" in STOP_ROUTES and _has_operator_key(conn):
        return None                                             # before any lookup: nothing may hold up a stop
    if customer_may_call(method, path) or await is_operator(user.get("id")):
        return None
    return REFUSED


async def is_customer(conn: HTTPConnection) -> bool:
    """For a customer route whose answer also holds something only the operator should read."""
    from app.api.auth_deps import current_user
    return settings.auth_enabled and not await is_operator((current_user(conn) or {}).get("id"))


async def require_operator(conn: HTTPConnection) -> None:
    """For the half of a stop route that is not a stop. A key is not enough here."""
    from fastapi import HTTPException

    from app.api.auth_deps import current_user
    if settings.auth_enabled and not await is_operator(current_user(conn).get("id")):
        raise HTTPException(status_code=403, detail=REFUSED)
