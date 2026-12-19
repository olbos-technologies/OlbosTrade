"""R1: route safeguard. Attach ``Depends(require_broker_writes)`` to every route that can place, modify, cancel or flatten a
broker order. With ``BROKER_WRITES_ENABLED`` off the route answers 409 with a stable error code BEFORE its handler runs, so
nothing is half-done (no signal status change, no claim, no database row) and no broker call is attempted.

Kill-switch routes are deliberately NOT gated: they must still set the local entry halt. They report the unavailable
cancel/flatten explicitly instead (see ``kill_switch.engage``).
"""
from __future__ import annotations

from fastapi import HTTPException

from app.broker.write_guard import ENV_FLAG, writes_enabled

ERROR_CODE = "broker_writes_disabled"


async def require_broker_writes() -> None:
    if not writes_enabled():
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": ERROR_CODE,
                "message": f"Broker writes are disabled on this deployment ({ENV_FLAG} is not on). Nothing was sent to the broker.",
            },
        )
