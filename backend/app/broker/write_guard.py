"""R1 — the single choke point for every broker WRITE.

A broker write is anything that can place, modify, cancel or flatten an order: ``ib.placeOrder`` (which also
modifies, by reusing an order id), ``ib.cancelOrder``, ``ib.reqGlobalCancel``, and any non-GET request to a
broker's trading API. Every one of them in this codebase goes through a function in this module, and a completeness
test (``test_broker_write_guard.py``) fails CI if a raw write call appears anywhere else under ``app/``.

The setting is ``BROKER_WRITES_ENABLED`` and it FAILS CLOSED: unset, empty or malformed means OFF. Only the exact
values ``true`` / ``1`` / ``yes`` (case-insensitive, trimmed) enable writes. It is read from the process
environment at every call, never cached, so it cannot be changed by a request and a test can change it.

This is deliberately independent of ``EXECUTION_ENABLED`` and of the execution mode and kill switch, all of which
are policies the application can change at runtime or which leave cancels open. This one is a deployment property.

Activation (turning writes on) is a separate, owner-approved act. Nothing in this module turns it on.
"""
from __future__ import annotations

import os
import threading
from typing import Any

from app.utils.logger import get_logger

logger = get_logger(__name__)

ENV_FLAG = "BROKER_WRITES_ENABLED"
ENV_MARKER_DIR = "BROKER_WRITES_HOST_MARKER_DIR"          # a read-only mount of the host's /etc/olbos
MARKER_NAME = "gateway-manual-start"
_TRUE = {"true", "1", "yes"}

_lock = threading.Lock()
_refused = 0


class BrokerWritesDisabledError(RuntimeError):
    """A broker write was attempted while ``BROKER_WRITES_ENABLED`` is not on."""


def writes_enabled() -> bool:
    """True only for an explicit, well-formed 'on'. Missing, empty or malformed is OFF."""
    return os.environ.get(ENV_FLAG, "").strip().lower() in _TRUE


def refused_count() -> int:
    return _refused


def reset_refused_count_for_tests() -> None:
    global _refused
    with _lock:
        _refused = 0


def require_writes(operation: str) -> None:
    """Raise ``BrokerWritesDisabledError`` (loudly, counted) unless writes are explicitly enabled."""
    global _refused
    if writes_enabled():
        return
    with _lock:
        _refused += 1
    logger.critical("BROKER WRITE REFUSED: %s attempted while %s is not on (refused so far: %d)", operation, ENV_FLAG, _refused)
    raise BrokerWritesDisabledError(f"{operation} refused: broker writes are disabled on this deployment ({ENV_FLAG} is not on)")


def status() -> dict[str, Any]:
    """Safe to expose on a health detail: no values from the environment other than the boolean."""
    return {"broker_writes_enabled": writes_enabled(), "broker_writes_refused": _refused}


# ── IB (ib_insync) writes ──────────────────────────────────────────────────

def ib_place_order(ib: Any, contract: Any, order: Any) -> Any:
    require_writes("ib.placeOrder")
    return ib.placeOrder(contract, order)


def ib_cancel_order(ib: Any, order: Any) -> Any:
    require_writes("ib.cancelOrder")
    return ib.cancelOrder(order)


def ib_global_cancel(ib: Any) -> Any:
    require_writes("ib.reqGlobalCancel")
    return ib.reqGlobalCancel()


def make_guarded_ib() -> Any:
    """Build an ``IB`` whose own write methods are guarded, so a caller that reaches ``client.ib`` directly (or any other
    constructor that uses this) still cannot write. ``ib_insync`` is imported here, not at module import."""
    from ib_insync import IB

    class GuardedIB(IB):
        def placeOrder(self, contract, order):                # noqa: N802 - ib_insync's names
            require_writes("GuardedIB.placeOrder")
            return super().placeOrder(contract, order)

        def cancelOrder(self, order, *args, **kwargs):        # noqa: N802
            require_writes("GuardedIB.cancelOrder")
            return super().cancelOrder(order, *args, **kwargs)

        def reqGlobalCancel(self):                            # noqa: N802
            require_writes("GuardedIB.reqGlobalCancel")
            return super().reqGlobalCancel()

    return GuardedIB()


# ── HTTP broker writes ─────────────────────────────────────────────────────

def http_write_allowed(method: str, url: str) -> None:
    """Call before any non-GET request to a broker's trading API."""
    if str(method).upper() in ("GET", "HEAD", "OPTIONS"):
        return
    require_writes(f"HTTP {str(method).upper()} to a broker trading endpoint")


# ── startup ────────────────────────────────────────────────────────────────

class WriteGuardStartupError(RuntimeError):
    pass


def check_startup() -> None:
    """Fail closed at startup.

    * If a host-marker directory is configured (the production candidate mounts the host's ``/etc/olbos`` read-only), it
      MUST be readable: an unreadable or missing mount is a startup failure, never "marker absent".
    * Writes enabled while the manual-start marker is visible is a startup failure. The marker never substitutes for the
      owner's activation: it can only veto.
    """
    marker_dir = os.environ.get(ENV_MARKER_DIR, "").strip()
    marker_present = False
    if marker_dir:
        if not (os.path.isdir(marker_dir) and os.access(marker_dir, os.R_OK | os.X_OK)):
            raise WriteGuardStartupError(f"{ENV_MARKER_DIR} is set but the directory is missing or unreadable; refusing to start")
        marker_present = os.path.exists(os.path.join(marker_dir, MARKER_NAME))
    if writes_enabled() and marker_present:
        raise WriteGuardStartupError(
            f"{ENV_FLAG} is on while the host's manual-start marker is present; refusing to start. "
            "Activation needs the owner's written approval and a reviewed change that removes the marker.")
    logger.info("broker write guard: writes_enabled=%s marker_dir_configured=%s marker_present=%s",
                writes_enabled(), bool(marker_dir), marker_present)
