"""
Master Kill Switch — OlbosTrade's emergency stop.

FIX #11: Fully implemented kill switch with:
  - Immediate scheduler pause (no new signals fire)
  - Cancel all open broker orders
  - Flatten all open positions at market
  - Persist GuardrailEvent to DB so state survives restart
  - Singleton pattern — one instance shared across the app

USAGE:
    from app.services.kill_switch import kill_switch_service
    await kill_switch_service.engage("daily loss limit exceeded")
"""

import asyncio
import time
from datetime import datetime, timezone
from typing import Optional

from app.broker.broker_interface import BrokerInterface, SpreadLeg, SpreadOrder
from app.broker.write_guard import KILL_SWITCH_BROKER_ACTIONS_UNAVAILABLE, writes_enabled
from app.core.database import AsyncSessionLocal
from app.models.risk_state import GuardrailEvent
from app.utils.logger import get_logger
from decimal import Decimal

logger = get_logger(__name__)

# rehydrate() runs at start-up, when the database is the most likely component
# to not be ready yet. Retry before concluding the state is unreadable, so a
# slow boot does not halt trading; only a genuinely unreadable state does.
_REHYDRATE_ATTEMPTS = 3
_REHYDRATE_BACKOFF_SECONDS = 1.5


class KillSwitchError(Exception):
    """Raised when kill switch encounters a non-recoverable error."""
    pass


class KillSwitch:
    """
    FIX #11: Functional kill switch with full position flattening.

    Thread-safe via asyncio.Lock.
    Persists engaged state to DB so restarts don't re-enable trading.
    """

    def __init__(self) -> None:
        self._engaged = False
        self._entry_epoch = 0
        self._engaged_at: Optional[datetime] = None
        self._reason: Optional[str] = None
        # True when engaged only because startup could not read the real state.
        # Surfaced in status() so an operator can tell a fail-closed halt apart
        # from one something actually triggered.
        self._rehydrate_unverified = False
        self._lock = asyncio.Lock()
        self._broker: Optional[BrokerInterface] = None
        self._scheduler = None  # injected after startup

    def configure(self, broker: BrokerInterface, scheduler=None) -> None:
        """Inject dependencies after startup (avoids circular imports)."""
        self._broker = broker
        self._scheduler = scheduler

    @property
    def is_engaged(self) -> bool:
        return self._engaged

    @property
    def entry_epoch(self) -> int:
        return self._entry_epoch

    @property
    def status(self) -> dict:
        return {
            "engaged": self._engaged,
            "engaged_at": self._engaged_at.isoformat() if self._engaged_at else None,
            "reason": self._reason,
            "rehydrate_unverified": self._rehydrate_unverified,
        }

    async def engage(self, reason: str = "manual") -> dict:
        """
        Engage the kill switch.

        Steps (in order — each step is attempted even if prior step fails):
        1. Set engaged flag immediately (stops all new logic)
        2. Pause APScheduler (no new signal cycles)
        3. Cancel all open broker orders
        4. Flatten all open positions at market
        5. Persist GuardrailEvent to database

        Returns dict with results of each step.
        """
        async with self._lock:
            if self._engaged:
                # Re-engaging is how an operator asks "did it work?" after a
                # stop that reported errors. Returning early said
                # "already_engaged" and nothing else, which reads as
                # reassurance while unresolved orders and residual positions
                # sit untouched. Re-verify and answer with the exposure.
                logger.warning(
                    "Kill switch already engaged — re-verifying exposure "
                    "rather than reporting success"
                )
                recheck: dict = {
                    "status": "already_engaged",
                    "reason": self._reason,
                    "errors": [],
                    "unresolved_orders": {},
                    "reconciliation": {"performed": False, "flat": None},
                    "broker_writes_enabled": writes_enabled(),
                    "cancel_and_flatten": "attempted" if writes_enabled() else KILL_SWITCH_BROKER_ACTIONS_UNAVAILABLE,
                }
                if self._broker is not None:
                    await self._reconcile(recheck)
                return recheck

            self._engaged = True
            self._entry_epoch += 1
            self._engaged_at = datetime.now(timezone.utc)
            self._reason = reason

            logger.critical(
                "🛑 KILL SWITCH ENGAGED — reason: %s | time: %s",
                reason, self._engaged_at.isoformat(),
            )

        results: dict = {
            "reason": reason,
            "engaged_at": self._engaged_at.isoformat(),
            "scheduler_paused": False,
            "orders_cancelled": 0,
            "positions_flattened": 0,
            # Per-status tally of the closing orders. positions_flattened
            # counts every non-rejected result, so `submitted` (accepted, no
            # fill yet) and `partial` (residual exposure the caller MUST
            # handle) and `cancelled` all land in it. That number alone cannot
            # tell an operator whether the book is actually flat, which is the
            # only question that matters during a kill-switch event. Kept as-is
            # for the logs and the GuardrailEvent audit note; this is what the
            # UI should report.
            "flatten_statuses": {},
            # How many working orders the sweep found, and which ones are
            # still live. orders_cancelled alone cannot say whether the book
            # is clear.
            "orders_requested": 0,
            "unresolved_orders": {},
            "cancel_attempted": False,
            # Filled in by _reconcile(): what the broker still reports AFTER
            # the flatten orders went in. `flat` is the only field that
            # answers "is the account actually out", and it is never asserted
            # from the fact that closing orders were accepted.
            "reconciliation": {"performed": False, "flat": None},
            "db_persisted": False,
            "errors": [],
            # R1: whether broker mutations were even possible. When writes are disabled the entry halt is still set and
            # persisted, but cancel and flatten are NOT attempted and this says so in so many words.
            "broker_writes_enabled": True,
            "cancel_and_flatten": "attempted",
        }
        writes_off = not writes_enabled()
        if writes_off:
            results["broker_writes_enabled"] = False
            results["cancel_and_flatten"] = KILL_SWITCH_BROKER_ACTIONS_UNAVAILABLE
            logger.critical("Kill switch: broker writes are DISABLED — the entry halt is set, but orders are NOT cancelled and "
                            "positions are NOT flattened (no broker mutation will be sent)")

        # ── Step 1: Pause scheduler immediately ───────────────────────────
        try:
            if self._scheduler is not None:
                self._scheduler.pause()
                results["scheduler_paused"] = True
                logger.info("Kill switch: scheduler paused")
            else:
                results["errors"].append("scheduler_not_configured")
        except Exception as exc:
            results["errors"].append(f"scheduler_pause: {exc}")
            logger.error("Kill switch: failed to pause scheduler: %s", exc)

        # ── Step 2: Cancel all open orders ────────────────────────────────
        # Broker-neutral. This used to sit inside `if hasattr(self._broker,
        # "ib")`, so on Alpaca the entire step was skipped — silently, with no
        # error recorded, leaving orders_cancelled at 0. A caller could not
        # tell "cancelled nothing because there was nothing" from "never
        # tried", and working orders stayed live at the broker while the
        # positions underneath them were flattened.
        if self._broker is not None and not writes_off:
            try:
                sweep = await self._broker.cancel_all_open_orders()
                results["orders_cancelled"] = sweep.cancelled
                results["orders_requested"] = sweep.requested
                if sweep.enumeration_error:
                    results["errors"].append(
                        f"cancel_enumerate: {sweep.enumeration_error}"
                    )
                for oid, why in sweep.unresolved.items():
                    results["unresolved_orders"][oid] = why
                    results["errors"].append(f"cancel_order_{oid}: {why}")
                logger.info(
                    "Kill switch: cancelled %d of %d open orders (%d unresolved)",
                    sweep.cancelled, sweep.requested, len(sweep.unresolved),
                )
            except Exception as exc:
                # A failure here means the book is NOT known to be clear.
                results["errors"].append(f"cancel_orders: {exc}")
                results["cancel_attempted"] = False
                logger.error("Kill switch: failed to cancel orders: %s", exc)
            else:
                results["cancel_attempted"] = True

            # ── Step 3: Flatten all open positions at market ───────────────
            try:
                positions = await self._broker.get_positions()
                logger.info(
                    "Kill switch: flattening %d positions", len(positions)
                )

                flatten_tasks = []
                for pos in positions:
                    # Skip already-flat positions (defensive — IBKR sometimes
                    # returns zero-quantity rows).
                    if pos.quantity == 0:
                        continue

                    close_action = "SELL" if pos.quantity > 0 else "BUY"

                    # Equity / ETF positions use the strike==0 sentinel from
                    # get_positions(). They MUST be flattened with a plain equity
                    # market order — sending them through an options combo would
                    # fail to qualify and leave the position naked.
                    if pos.strike == Decimal("0"):
                        flatten_tasks.append(
                            self._flatten_equity(pos, close_action, results)
                        )
                        continue

                    flatten_order = SpreadOrder(
                        strategy="kill_switch_flatten",
                        underlying=pos.underlying,
                        legs=[
                            SpreadLeg(
                                # Use the ROOT underlying symbol (e.g. "SPY"), not
                                # the OCC localSymbol — Option contracts are
                                # qualified from the root or qualification fails.
                                symbol=pos.underlying,
                                strike=pos.strike,
                                expiration=pos.expiration,
                                option_type=pos.option_type,
                                action=close_action,
                                quantity=abs(pos.quantity),
                                # This leg CLOSES. Without it the broker is
                                # asked to open a naked short in the contract
                                # being flattened, which Alpaca rejects as a
                                # position-intent mismatch — so the flatten
                                # silently did nothing on that broker.
                                intent="close",
                            )
                        ],
                        limit_price=Decimal("0"),
                        order_type="MKT",  # market order — fill at any price
                        time_in_force="DAY",
                    )
                    flatten_tasks.append(
                        self._flatten_position(flatten_order, pos.symbol, results)
                    )

                # Run all flatten orders concurrently
                await asyncio.gather(*flatten_tasks, return_exceptions=True)

            except Exception as exc:
                results["errors"].append(f"get_positions: {exc}")
                logger.error("Kill switch: failed to fetch positions for flattening: %s", exc)
        elif writes_off:
            pass                                    # reported via results["cancel_and_flatten"]; nothing was sent
        else:
            results["errors"].append("broker_not_configured")
            logger.error("Kill switch: broker not configured — positions NOT flattened")

        # ── Step 3b: Reconcile — is the account ACTUALLY flat? ─────────────
        # Accepted closing orders are not closed positions. A market order can
        # be accepted and sit unfilled, fill partially, or be cancelled by the
        # venue, and positions_flattened counts all of those as successes. The
        # only way to answer "is the book out" is to ask the broker again.
        if self._broker is not None:
            await self._reconcile(results)

        # ── Step 4: Persist to database ────────────────────────────────────
        try:
            async with AsyncSessionLocal() as session:
                event = GuardrailEvent(
                    event_type="kill_switch",
                    notes=(
                        f"reason={reason} | "
                        f"orders_cancelled={results['orders_cancelled']} | "
                        f"positions_flattened={results['positions_flattened']} | "
                        f"errors={results['errors']}"
                    ),
                )
                session.add(event)
                await session.commit()
            results["db_persisted"] = True
            logger.info("Kill switch: event persisted to DB")
        except Exception as exc:
            results["errors"].append(f"db_persist: {exc}")
            logger.error("Kill switch: failed to persist to DB: %s", exc)

        # Summary log
        if results["errors"]:
            logger.critical(
                "Kill switch completed WITH ERRORS — manual review required. "
                "Errors: %s", results["errors"]
            )
        else:
            logger.info(
                "Kill switch complete — %d orders cancelled, %d positions flattened",
                results["orders_cancelled"], results["positions_flattened"],
            )

        return results

    async def _reconcile(self, results: dict) -> None:
        """Re-read the broker and record what exposure is actually left.

        Never infers flatness from what was submitted. `flat` is True only
        when the broker reports no non-zero positions AND no order was left
        unresolved; it is None — unknown, not False — when the read itself
        failed, because "could not check" and "checked and found nothing" are
        different states and only one of them is safe to act on.
        """
        rec = results["reconciliation"]
        rec["performed"] = True
        try:
            positions = await self._broker.get_positions()
        except Exception as exc:
            rec["flat"] = None
            rec["error"] = f"{type(exc).__name__}: {exc}"
            results["errors"].append(f"reconcile: {exc}")
            logger.critical(
                "Kill switch: could NOT verify the account is flat (%s). "
                "Residual exposure is unknown — treat as live.", exc,
            )
            return

        residual = [
            {
                "symbol": getattr(p, "symbol", "?"),
                "quantity": str(getattr(p, "quantity", "?")),
            }
            for p in positions
            if getattr(p, "quantity", 0) != 0
        ]
        rec["residual_positions"] = residual
        rec["unresolved_orders"] = len(results["unresolved_orders"])
        rec["flat"] = not residual and not results["unresolved_orders"]

        if not writes_enabled():
            # R1: nothing was cancelled, so an empty `unresolved_orders` says NOTHING about the order book. Positions alone
            # never establish flat: read the book (read-only) and validate it. Unknown stays unknown.
            rec["orders_verified"], rec["resting_orders"] = await self._read_resting_orders()
            # Not an account-wide clearance: get_positions reads the portfolio cache and filters asset types. Final broker
            # reconciliation must independently verify the whole account and its current orders.
            rec["authoritative"] = False
            rec["scope"] = "supported_positions_snapshot_and_open_order_read_not_account_wide_clearance"
            if rec["orders_verified"] is not True:
                rec["flat"] = None
                rec["reason"] = "resting_orders_unverified"
                logger.critical("Kill switch: broker writes are disabled and the order book could NOT be verified — flat is UNKNOWN, "
                                "resting orders may still be live")
                return
            if rec["resting_orders"]:
                rec["flat"] = False

        if rec["flat"]:
            logger.info("Kill switch: reconciled — account is flat")
        else:
            logger.critical(
                "Kill switch: NOT flat after flattening — %d position(s) and "
                "%d unresolved order(s) remain: %s",
                len(residual), len(results["unresolved_orders"]), residual,
            )

    async def _read_resting_orders(self) -> tuple[Optional[bool], Optional[int]]:
        """Read-only. Returns (verified, count): verified is True only for a freshly read, well-formed book; anything else
        (no such read on this broker, a failed read, a cached or malformed answer) is (False, None). Never mutates."""
        reader = getattr(self._broker, "get_open_orders", None)
        if reader is None:
            return False, None
        try:
            book = await reader(refresh=True)
        except Exception as exc:
            logger.error("Kill switch: could not read the order book: %s", type(exc).__name__)
            return False, None
        if not isinstance(book, dict) or book.get("source") != "refreshed" or not isinstance(book.get("orders"), list):
            return False, None
        if not all(isinstance(o, dict) for o in book["orders"]):
            return False, None
        # A status must be a string. Anything else (missing, a list, a dict, a number) is unknown, never "not resting".
        if not all(isinstance(o.get("status"), str) for o in book["orders"]):
            return False, None
        # Only what ib_insync itself treats as done. IBKR documents "Inactive" as an order that exists but is not yet
        # activated or transmitted, so it is NOT resolved and counts as resting.
        terminal = frozenset({"Cancelled", "ApiCancelled", "Filled"})
        return True, sum(1 for o in book["orders"] if o["status"] not in terminal)

    async def _flatten_position(
        self, order: SpreadOrder, symbol: str, results: dict
    ) -> None:
        """Attempt to flatten a single options position, logging success/failure."""
        try:
            from app.services.execution_interlock import submission_scope
            with submission_scope(None):
                result = await self._broker.place_order(order)
            status = getattr(result, "status", None)
            if status == "rejected":
                msg = getattr(result, "message", "") or ""
                results["errors"].append(f"flatten_{symbol}: rejected {msg}".strip())
                logger.error("Kill switch: flatten REJECTED for %s — %s", symbol, msg)
                return
            results["positions_flattened"] += 1
            results["flatten_statuses"][str(status)] = (
                results["flatten_statuses"].get(str(status), 0) + 1
            )
            logger.info("Kill switch: flattened %s (status=%s)", symbol, status)
        except Exception as exc:
            results["errors"].append(f"flatten_{symbol}: {exc}")
            logger.error("Kill switch: failed to flatten %s: %s", symbol, exc)

    async def _flatten_equity(self, pos, close_action: str, results: dict) -> None:
        """Flatten a single equity/ETF position via a plain market order."""
        symbol = pos.symbol
        try:
            from app.services.execution_interlock import submission_scope
            with submission_scope(None):
                result = await self._broker.place_equity_order(
                    ticker=symbol,
                    qty=abs(pos.quantity),
                    side=close_action,
                    order_type="market",
                )
            status = getattr(result, "status", None)
            if status == "rejected":
                msg = getattr(result, "message", "") or ""
                results["errors"].append(f"flatten_equity_{symbol}: rejected {msg}".strip())
                logger.error("Kill switch: equity flatten REJECTED for %s — %s", symbol, msg)
                return
            results["positions_flattened"] += 1
            results["flatten_statuses"][str(status)] = (
                results["flatten_statuses"].get(str(status), 0) + 1
            )
            logger.info("Kill switch: flattened equity %s (status=%s)", symbol, status)
        except Exception as exc:
            results["errors"].append(f"flatten_equity_{symbol}: {exc}")
            logger.error("Kill switch: failed to flatten equity %s: %s", symbol, exc)

    async def reset(self, authorization_code: str = "") -> dict:
        """
        Reset kill switch after manual review.
        Requires authorization_code matching settings.kill_switch_reset_code.
        """
        from app.core.config import settings

        expected = (settings.kill_switch_reset_code or "").strip()
        if not expected:
            return {
                "reset": False,
                "reason": "Kill-switch reset is not configured. "
                          "Set KILL_SWITCH_RESET_CODE on the server.",
            }
        if not authorization_code or authorization_code != expected:
            return {
                "reset": False,
                "reason": "Invalid authorization code.",
            }

        async with self._lock:
            self._engaged = False
            self._engaged_at = None
            self._reason = None

        if self._scheduler is not None:
            self._scheduler.resume()

        # Persist the reset so a restart does NOT re-engage from the prior
        # engage event (rehydrate() reads the most recent event of either type).
        try:
            async with AsyncSessionLocal() as session:
                session.add(GuardrailEvent(
                    event_type="kill_switch_reset",
                    notes="manual reset via authorization_code",
                ))
                await session.commit()
        except Exception as exc:
            logger.error("Kill switch: failed to persist reset event: %s", exc)

        logger.warning("Kill switch RESET — trading re-enabled after manual review")
        return {"reset": True, "trading_enabled": True}

    async def rehydrate(self) -> None:
        """
        Restore engaged state from the DB on startup.

        The kill switch is a safety control — if it was engaged when the process
        died/restarted, it MUST come back engaged, or a restart would silently
        re-enable trading. Reads the most recent kill_switch / kill_switch_reset
        event: if the latest is an engage with no later reset, re-engage (flag
        only — positions were already flattened when it first engaged).
        """
        try:
            from sqlalchemy import select

            # Retry before concluding the state is unreadable. rehydrate() runs
            # during start-up, where the database is the single most likely
            # thing to not be ready yet; failing closed on the first blip would
            # halt trading every slow boot.
            row = None
            last_exc: Optional[Exception] = None
            for attempt in range(_REHYDRATE_ATTEMPTS):
                try:
                    async with AsyncSessionLocal() as session:
                        row = (await session.execute(
                            select(GuardrailEvent)
                            .where(GuardrailEvent.event_type.in_(("kill_switch", "kill_switch_reset")))
                            .order_by(GuardrailEvent.timestamp.desc())
                            .limit(1)
                        )).scalar_one_or_none()
                    last_exc = None
                    break
                except Exception as exc:  # noqa: PERF203 - retry is the point
                    last_exc = exc
                    if attempt < _REHYDRATE_ATTEMPTS - 1:
                        logger.warning(
                            "Kill switch rehydrate attempt %d/%d failed, retrying: %s",
                            attempt + 1, _REHYDRATE_ATTEMPTS, exc,
                        )
                        await asyncio.sleep(_REHYDRATE_BACKOFF_SECONDS * (attempt + 1))
            if last_exc is not None:
                raise last_exc
            if row is not None and row.event_type == "kill_switch":
                async with self._lock:
                    self._engaged = True
                    self._entry_epoch += 1
                    self._engaged_at = row.timestamp
                    self._reason = "restored as engaged after restart"
                logger.critical(
                    "🛑 Kill switch RESTORED as ENGAGED from DB (last engage at %s) — "
                    "trading stays halted until a manual reset.",
                    row.timestamp.isoformat() if row.timestamp else "unknown",
                )
        except Exception as exc:
            # Fail CLOSED. The docstring above states the contract this used to
            # break: "if it was engaged when the process died/restarted, it MUST
            # come back engaged, or a restart would silently re-enable trading."
            # The previous behaviour here was to log and leave _engaged False —
            # which is exactly that silent re-enable, reached by nothing more
            # exotic than the DB not accepting connections yet during container
            # start-up ordering.
            #
            # An unreadable state is not evidence of a clear switch, so it is
            # treated as engaged. The asymmetry is deliberate and cheap: a
            # spurious halt costs an operator one deliberate reset, while a
            # spurious resume re-enables trading after a halt that something
            # thought was necessary. The app cannot trade without the DB
            # anyway — guardrails, trade recording and the portfolio gate all
            # read it — so halting on an unreadable DB forbids nothing that
            # would otherwise have worked.
            async with self._lock:
                self._engaged = True
                self._entry_epoch += 1
                self._engaged_at = datetime.now(timezone.utc)
                self._reason = "engaged state could not be read at startup — failing closed"
                self._rehydrate_unverified = True
            logger.critical(
                "🛑 Kill switch state UNREADABLE at startup (%s) — failing closed, "
                "trading halted until a manual reset. This is not necessarily a real "
                "engage: the DB read failed after %d attempts.", exc, _REHYDRATE_ATTEMPTS,
            )


# ── Singleton instance ────────────────────────────────────────────────────────
# Import this instance everywhere — do not instantiate KillSwitch directly
kill_switch_service = KillSwitch()
