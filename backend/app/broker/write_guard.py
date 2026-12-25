"""R1 — the single choke point for every broker WRITE.

A broker write is anything that can place, modify, cancel or flatten an order: ``ib.placeOrder`` (which also
modifies, by reusing an order id), ``ib.cancelOrder``, ``ib.reqGlobalCancel``, and any non-GET request to a
broker's trading API. Every one of them in this codebase goes through a function in this module, and a completeness
test (``test_broker_write_guard.py``) fails CI if a raw write call appears anywhere else under ``app/``.

The setting is ``BROKER_WRITES_ENABLED`` and it FAILS CLOSED: unset, empty or malformed means OFF. Only the exact
values ``true`` / ``1`` / ``yes`` (case-insensitive, trimmed) enable writes. It is read from the process
environment at every call, never cached, so it cannot be changed by a request and a test can change it.

One more value, ``host-approval``, leaves the decision to a file the application cannot write: ``trading-approval`` in the host's
marker directory. Writes are on only while that file is owned by root, closed to other writers, unexpired and names this very
container, on a paper account. It is read again for every write, so deleting it stops new writes at once and nothing needs a restart.
Missing, unreadable, malformed or expired is OFF. See deploy/contabo/TRADING_ACTIVATION_DESIGN.md.

This is deliberately independent of ``EXECUTION_ENABLED`` and of the execution mode and kill switch, all of which
are policies the application can change at runtime or which leave cancels open. This one is a deployment property.

Activation (turning writes on) is a separate, owner-approved act. Nothing in this module turns it on.
"""
from __future__ import annotations

import os
import re
import socket
import stat
import threading
import time
from typing import Any

from app.utils.logger import get_logger

logger = get_logger(__name__)

ENV_FLAG = "BROKER_WRITES_ENABLED"
ENV_MARKER_DIR = "BROKER_WRITES_HOST_MARKER_DIR"          # a read-only mount of the host's /etc/olbos
MARKER_NAME = "gateway-manual-start"
_TRUE = {"true", "1", "yes"}
HOST_APPROVAL = "host-approval"
APPROVAL_NAME = "trading-approval"
MAX_APPROVAL_SECONDS = 31 * 24 * 3600
_APPROVAL = re.compile(rb"backend=([0-9a-f]{64})\nexpires=([1-9][0-9]{9})\n")
_APPROVAL_OWNER = 0                                        # root; a test cannot create root's files, so it replaces this

_lock = threading.Lock()
_refused = 0


class BrokerWritesDisabledError(RuntimeError):
    """A broker write was attempted while ``BROKER_WRITES_ENABLED`` is not on."""


def writes_enabled() -> bool:
    """True only for an explicit, well-formed 'on'. Missing, empty or malformed is OFF."""
    value = os.environ.get(ENV_FLAG, "").strip().lower()
    return value in _TRUE or (value == HOST_APPROVAL and _host_approval_valid())


def _host_approval_valid() -> bool:
    """Whether the host's approval file allows writes from this container right now. Never raises; any doubt is False."""
    directory = os.environ.get(ENV_MARKER_DIR, "").strip()
    if not directory or os.environ.get("IBKR_TRADING_MODE", "").strip().lower() != "paper":
        return False
    try:
        fd = os.open(os.path.join(directory, APPROVAL_NAME), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            st = os.fstat(fd)
            data = os.read(fd, 256)
        finally:
            os.close(fd)
        match = _APPROVAL.fullmatch(data)
        host = socket.gethostname()                        # Docker's default: the first 12 characters of the container id
        now = time.time()
        return bool(stat.S_ISREG(st.st_mode) and st.st_uid == _APPROVAL_OWNER and not st.st_mode & 0o022 and match
                    and re.fullmatch(r"[0-9a-f]{12}", host) and match[1].decode().startswith(host)
                    and now < int(match[2]) <= now + MAX_APPROVAL_SECONDS)
    except (OSError, ValueError):
        return False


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


KILL_SWITCH_BROKER_ACTIONS_UNAVAILABLE = "cancel_and_flatten_unavailable_writes_disabled"
_skipped_jobs = 0
_last_skip_log: dict[str, float] = {}


def skip_if_writes_off(job: str) -> bool:
    """For a scheduled job whose only effect is a broker write: True (and a rate-limited WARNING, plus a counter) when writes
    are off, so the job does nothing. Distinct from ``require_writes``: a skipped scheduler tick is expected, not an error."""
    global _skipped_jobs
    if writes_enabled():
        return False
    with _lock:
        _skipped_jobs += 1
        now = time.monotonic()
        due = now - _last_skip_log.get(job, -1e9) > 900
        if due:
            _last_skip_log[job] = now
    if due:
        logger.warning("scheduled job %s skipped: broker writes are disabled (%s is not on); it will not touch the broker", job, ENV_FLAG)
    return True


def reset_skipped_for_tests() -> None:
    global _skipped_jobs
    with _lock:
        _skipped_jobs = 0
        _last_skip_log.clear()


def status() -> dict[str, Any]:
    """Safe to expose on a health detail: no values from the environment other than the boolean."""
    return {"broker_writes_enabled": writes_enabled(), "broker_writes_refused": _refused, "scheduled_jobs_skipped": _skipped_jobs}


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


# Outgoing TWS/Gateway API message ids (ib_insync 0.9.86 ``Client``; pinned by tests/test_broker_write_guard.py).
#
# MUTATING — create, modify or cancel orders, or change account configuration:
#   3 placeOrder (also modification), 4 cancelOrder, 15 reqAutoOpenOrders (binds TWS-entered orders to this client),
#   19 replaceFA, 21 exerciseOptions, 58 reqGlobalCancel.
_IB_MUTATING_MSG_IDS = frozenset({3, 4, 15, 19, 21, 58})

# READ ALLOWLIST. While writes are OFF only these message ids may reach the Gateway; every other id — mutating, unreviewed,
# unknown, or unparsable — is refused. (With writes ON nothing here applies and Hetzner's behaviour is exactly as before.)
#   handshake:             71 startApi
#   market data & reference: 1/2 reqMktData/cancel, 9 reqContractDetails, 10/11 depth, 20/25 historical data/cancel,
#                          22/23/24 scanner, 49 reqCurrentTime, 50/51 real-time bars, 52/53 fundamental data,
#                          54-57 implied volatility/option price calculations, 59 reqMarketDataType, 78-91 reference data,
#                          96 historical ticks, 97/98 tick-by-tick
#   account, positions, orders (READS only): 5 reqOpenOrders, 6 reqAccountUpdates, 7 reqExecutions, 8 reqIds,
#                          16 reqAllOpenOrders, 17 reqManagedAccts, 61-64 positions/account summary, 74-77 multi-account,
#                          92-95 PnL, 99 reqCompletedOrders
# Deliberately NOT allowlisted although not order-mutating: 12/13 news bulletins, 14 setServerLogLevel, 18 requestFA,
# 65/66/72/73 verify/auth, 67-70 display groups, 100-103 WSH, 104 reqUserInfo — configuration, UI state, authentication or
# unused by this application; adding one is a reviewed change.
_IB_READ_MSG_IDS = frozenset(
    {71, 1, 2, 9, 10, 11, 20, 22, 23, 24, 25, 49, 50, 51, 52, 53, 54, 55, 56, 57, 59, 96, 97, 98}
    | set(range(78, 92))
    | {5, 6, 7, 8, 16, 17, 61, 62, 63, 64, 74, 75, 76, 77, 92, 93, 94, 95, 99}
)
assert _IB_READ_MSG_IDS.isdisjoint(_IB_MUTATING_MSG_IDS)
# Membership is tested on the canonical decimal STRING, so the message head is never converted with int(): that conversion
# raises ValueError for very long digit strings (Python's int/str limit) before any refusal could happen.
_IB_READ_MSG_ID_STRINGS = frozenset(str(i) for i in _IB_READ_MSG_IDS)
_wire_guard_installed = False


def _ib_message_is_allowlisted_read(msg: str) -> bool:
    """True for an empty queue flush or a message whose head is exactly the canonical decimal form of an allowlisted id.
    Pure string membership: no conversion, so no input (oversized, signed, padded, non-ASCII) can raise here."""
    if not msg:
        return True                                     # a queue flush: nothing new is sent
    return msg.split("\0", 1)[0] in _IB_READ_MSG_ID_STRINGS


def install_wire_guard() -> bool:
    """Patch ``ib_insync.client.Client.sendMsg`` — the one place every serialized outgoing message passes, whichever ``IB``
    or ``Client`` object, constructor, alias or attribute path produced it. Idempotent. Returns False only if ib_insync is
    not importable (then no IB object can exist)."""
    global _wire_guard_installed
    if _wire_guard_installed:
        return True
    try:
        from ib_insync.client import Client
    except ImportError:
        return False
    original = Client.sendMsg

    def guarded_sendMsg(self, msg):                       # noqa: N802 - ib_insync's name
        # Writes ON: everything passes (require_writes returns). Writes OFF: only the reviewed read allowlist passes.
        # Writes ON short-circuits before any parsing, so the enabled path is untouched whatever the message looks like.
        if not writes_enabled() and not _ib_message_is_allowlisted_read(msg):
            require_writes(f"IB wire message {msg.split(chr(0), 1)[0][:12]!r}")
        return original(self, msg)

    guarded_sendMsg._olbos_wire_guard = True
    Client.sendMsg = guarded_sendMsg
    _wire_guard_installed = True
    return True


def make_guarded_ib() -> Any:
    """Build an ``IB`` whose high-level write methods refuse early (before an order id is even allocated). The wire guard
    below them applies to every ``IB``/``Client`` regardless of how it was built."""
    from ib_insync import IB
    install_wire_guard()

    class GuardedIB(IB):
        def placeOrder(self, contract, order):                # noqa: N802
            require_writes("GuardedIB.placeOrder")
            return super().placeOrder(contract, order)

        def cancelOrder(self, order, *args, **kwargs):        # noqa: N802
            require_writes("GuardedIB.cancelOrder")
            return super().cancelOrder(order, *args, **kwargs)

        def reqGlobalCancel(self):                            # noqa: N802
            require_writes("GuardedIB.reqGlobalCancel")
            return super().reqGlobalCancel()

    return GuardedIB()


try:
    install_wire_guard()                                      # covers every IB built anywhere once this module is imported
except Exception:                                             # pragma: no cover - never let an import-time failure open a path
    logger.critical("could not install the IB wire guard", exc_info=True)


# ── HTTP broker writes ─────────────────────────────────────────────────────

_READ_VERBS = frozenset({"GET", "HEAD", "OPTIONS"})


def http_write_allowed(method: str, url: str = "") -> None:
    """Refuse any non-read verb while writes are off. Unknown verbs are writes."""
    if str(method).upper() in _READ_VERBS:
        return
    require_writes(f"HTTP {str(method).upper()} to a broker trading endpoint")


def _default_inner_transport() -> Any:
    import httpx
    return httpx.AsyncHTTPTransport()


def guarded_async_client(**kwargs: Any) -> Any:
    """The only way broker trading code builds an HTTP client. Its transport refuses every non-read verb while writes are
    off, so a bare ``client.request(...)``, ``send`` or any new verb helper is covered, not only ``post``/``delete``."""
    import httpx

    class GuardedAsyncTransport(httpx.AsyncBaseTransport):
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        async def handle_async_request(self, request: Any) -> Any:
            http_write_allowed(request.method, str(request.url))
            return await self._inner.handle_async_request(request)

        async def aclose(self) -> None:
            await self._inner.aclose()

    if "transport" in kwargs:
        raise TypeError("guarded_async_client builds its own transport")
    return httpx.AsyncClient(transport=GuardedAsyncTransport(_default_inner_transport()), **kwargs)


# ── startup ────────────────────────────────────────────────────────────────

class WriteGuardStartupError(RuntimeError):
    pass


def _marker_state(marker_dir: str) -> str:
    """'present' | 'absent'. Any inspection error other than "no such entry" raises: an unreadable or dangling marker
    must never be read as absent. Only the one named entry is inspected (no directory listing)."""
    try:
        st = os.stat(marker_dir)
    except OSError as exc:
        raise WriteGuardStartupError(f"{ENV_MARKER_DIR} is set but the directory cannot be inspected ({type(exc).__name__}); refusing to start") from None
    if not stat.S_ISDIR(st.st_mode):
        raise WriteGuardStartupError(f"{ENV_MARKER_DIR} is set but is not a directory; refusing to start")
    path = os.path.join(marker_dir, MARKER_NAME)
    try:
        os.lstat(path)                                  # lstat: a dangling symlink still counts as PRESENT
    except FileNotFoundError:
        return "absent"
    except OSError as exc:
        raise WriteGuardStartupError(f"the host marker cannot be inspected ({type(exc).__name__}); refusing to start") from None
    return "present"


def check_startup() -> None:
    """Fail closed at startup.

    * If a host-marker directory is configured (the production candidate mounts the host's ``/etc/olbos`` read-only), it
      MUST be inspectable, and the marker must be positively present or absent: any other result is a startup failure.
    * Writes enabled while the manual-start marker is visible is a startup failure. The marker never substitutes for the
      owner's activation: it can only veto. ``host-approval`` is not vetoed by it: the marker says only that the Gateway is started
      by hand, and the approval file is the owner's activation. That mode needs the marker directory, where the file lives.
    """
    if not _wire_guard_installed:
        try:
            import ib_insync  # noqa: F401
        except ImportError:
            pass                                          # no IB object can exist without the library
        else:
            raise WriteGuardStartupError("the IB wire guard is not installed although ib_insync is importable; refusing to start")
    marker_dir = os.environ.get(ENV_MARKER_DIR, "").strip()
    marker_present = False
    if marker_dir:
        marker_present = _marker_state(marker_dir) == "present"
    host_approval = os.environ.get(ENV_FLAG, "").strip().lower() == HOST_APPROVAL
    if host_approval and not marker_dir:
        raise WriteGuardStartupError(f"{ENV_FLAG}={HOST_APPROVAL} needs {ENV_MARKER_DIR}; refusing to start")
    if writes_enabled() and marker_present and not host_approval:
        raise WriteGuardStartupError(
            f"{ENV_FLAG} is on while the host's manual-start marker is present; refusing to start. "
            "Activation needs the owner's written approval and a reviewed change that removes the marker.")
    logger.info("broker write guard: writes_enabled=%s marker_dir_configured=%s marker_present=%s",
                writes_enabled(), bool(marker_dir), marker_present)
