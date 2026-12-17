"""Unavailable IBKR market-data stream. This route does not manage gateway sessions."""

from fastapi import APIRouter, HTTPException, WebSocket

from app.utils.logger import get_logger

logger = get_logger(__name__)
router = APIRouter()

_UNAVAILABLE = "Live market data unavailable. This endpoint does not disconnect or manage the IBKR Gateway."


@router.get("/live/status")
async def get_live_status() -> dict:
    """Report stream availability, never brokerage session or order status."""
    return {
        "available": False,
        "data_source": "unavailable",
        "gateway_session_managed": False,
        "is_paused": None,
        "active_connections": 0,
        "subscriptions": 0,
        "subscription_keys": [],
    }


@router.post("/live/pause")
async def pause_live_data() -> None:
    """Refuse the retired simulation control; never imply session handover."""
    raise HTTPException(status_code=503, detail=_UNAVAILABLE)


@router.post("/live/resume")
async def resume_live_data() -> None:
    """Refuse the retired simulation control; no live stream exists."""
    raise HTTPException(status_code=503, detail=_UNAVAILABLE)


@router.websocket("/live")
async def websocket_live_data(websocket: WebSocket):
    """Reserve the route for a future reviewed broker-backed stream."""
    await websocket.close(code=1013, reason="Live market data unavailable")


async def startup_ibkr_live():
    """Preserve the application lifecycle interface; start no worker."""
    logger.info("IBKR live stream unavailable: no broker-backed implementation")


async def shutdown_ibkr_live():
    """Preserve the application lifecycle interface; no worker to stop."""
