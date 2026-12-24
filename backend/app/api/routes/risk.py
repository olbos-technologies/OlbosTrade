"""
Risk monitoring routes.
FIX #11: Kill switch route now fully implemented — cancels orders, flattens positions.
"""
from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, func, and_, case
from starlette.requests import HTTPConnection

from app.broker.write_guard import KILL_SWITCH_BROKER_ACTIONS_UNAVAILABLE, writes_enabled
from app.api.deps import require_api_key, require_api_key_configured
from app.api.scope_deps import scope_or_401
from app.services.trade_scope import owned_by
from app.api.rate_limit import rate_limit
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.reconciliation_snapshot import ReconciliationSnapshot
from app.models.trade import Trade
from app.models.risk_state import PortfolioSnapshot

# ibkr_coordinator's own default (30s) is too slow for these polled UI
# routes — get_account_summary() can stall for the full default when the
# broker connection is degraded, making the route itself look hung.
ACCOUNT_SUMMARY_TIMEOUT_SECONDS = 5.0
from app.services.kill_switch import kill_switch_service
from app.services.position_reconciler import PositionReconciler, ReconciliationError


router = APIRouter()


class KillSwitchResetRequest(BaseModel):
    authorization_code: str


def _serialize_reconciliation_snapshot(snapshot: ReconciliationSnapshot) -> dict:
    return {
        "status": snapshot.status,
        "clean": snapshot.clean,
        "source": snapshot.source,
        "broker_name": snapshot.broker_name,
        "broker_position_count": snapshot.broker_position_count,
        "db_open_trade_count": snapshot.db_open_trade_count,
        "untracked_at_broker": snapshot.untracked_at_broker or [],
        "phantom_in_db": snapshot.phantom_in_db or [],
        "quantity_mismatches": snapshot.quantity_mismatches or [],
        "warnings": snapshot.warnings or [],
        "error_message": snapshot.error_message,
        "checked_at": snapshot.checked_at.isoformat(),
        "created_at": snapshot.created_at.isoformat() if snapshot.created_at else None,
    }


@router.get("/portfolio-state")
async def get_portfolio_state(conn: HTTPConnection):
    """
    Real portfolio state: account value from broker + guardrail metrics from DB.

    The DB metrics are the caller's own — open count, realised P&L and the
    consecutive-loss streak. Left desk-wide they would be a plain cross-tenant
    channel: one tenant's losing streak is visible in another's risk panel.

    This is a *display*, not the gate. The guardrail that refuses an entry
    reads `trade_desk._fetch_portfolio_state`, which stays desk-wide because
    the limits in TRADING_POLICY.md (5 concurrent positions, 2% daily loss)
    are per-account caps on one broker account; dividing them per tenant would
    multiply the desk's real exposure by the tenant count. So these numbers
    can read lower than the ones that block an entry.
    """
    try:
        from app.broker.broker_factory import get_broker
        from app.broker.ibkr_coordinator import Priority, ibkr_coordinator
        broker = get_broker()
        acct   = await ibkr_coordinator.submit(
            Priority.P0, broker.get_account_summary, key="account_summary", req_type="ACCOUNT_SUMMARY",
            timeout=ACCOUNT_SUMMARY_TIMEOUT_SECONDS,
        )
        live_value    = float(acct.net_liquidation)
        from app.services.account_state import capped_capital
        acct_value    = capped_capital(live_value)
        buying_power  = float(acct.buying_power)
        cash          = float(acct.cash_balance)
    except Exception as exc:
        live_value   = None
        acct_value   = settings.starting_capital
        buying_power = settings.starting_capital
        cash         = settings.starting_capital
        broker_error = str(exc)
    else:
        broker_error = None

    try:
        today = date.today()
        week_start  = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)

        async with AsyncSessionLocal() as session:
            def _pnl_window(from_date: date):
                return select(func.coalesce(func.sum(Trade.pnl), 0)).where(
                    and_(Trade.status == "closed", func.date(Trade.exit_date) >= from_date)
                )

            daily_pnl   = float((await session.execute(_pnl_window(today))).scalar() or 0)
            weekly_pnl  = float((await session.execute(_pnl_window(week_start))).scalar() or 0)
            monthly_pnl = float((await session.execute(_pnl_window(month_start))).scalar() or 0)

            trades_today = int((await session.execute(
                select(func.count(Trade.id)).where(
                    and_(Trade.status == "closed", func.date(Trade.exit_date) == today)
                )
            )).scalar() or 0)

            org_id = await scope_or_401(session, conn)
            open_count = int((await session.execute(
                select(func.count(Trade.id)).where(owned_by(org_id), Trade.status == "open")
            )).scalar() or 0)

            # Consecutive losses — count backwards from most recent closed trade
            recent = (await session.execute(
                select(Trade.pnl).where(owned_by(org_id), Trade.status == "closed")
                .order_by(Trade.exit_date.desc()).limit(20)
            )).scalars().all()
            consecutive_losses = 0
            for p in recent:
                if (p or 0) < 0:
                    consecutive_losses += 1
                else:
                    break

        daily_loss_pct   = abs(daily_pnl)   / settings.starting_capital if daily_pnl   < 0 else 0.0
        weekly_loss_pct  = abs(weekly_pnl)  / settings.starting_capital if weekly_pnl  < 0 else 0.0
        monthly_loss_pct = abs(monthly_pnl) / settings.starting_capital if monthly_pnl < 0 else 0.0
        total_pnl        = acct_value - settings.starting_capital

        return {
            "state": {
                "account_value":       acct_value,
                "cash":                cash,
                "buying_power":        buying_power,
                "starting_capital":    settings.starting_capital,
                # The desk's capital vs the whole account: when TRADING_CAPITAL_BASE
                # is set, account_value above is the capped figure and the P&L and
                # return derived from it are the desk's, not the account's.
                "account_value_live":  live_value,
                "trading_capital_base": settings.effective_trading_capital_base or None,
                "total_pnl":           round(total_pnl, 2),
                "return_pct":          round(total_pnl / settings.starting_capital * 100, 2),
                "daily_pnl":           round(daily_pnl, 2),
                "weekly_pnl":          round(weekly_pnl, 2),
                "monthly_pnl":         round(monthly_pnl, 2),
                "daily_loss_pct":      round(daily_loss_pct, 4),
                "weekly_loss_pct":     round(weekly_loss_pct, 4),
                "monthly_loss_pct":    round(monthly_loss_pct, 4),
                "open_positions":      open_count,
                "trades_today":        trades_today,
                "consecutive_losses":  consecutive_losses,
                # The limits the guardrail engine ENFORCES, not the plain MAX_* settings:
                # in paper-visibility mode those are ignored and PAPER_VISIBILITY_*
                # apply. This route used to report the plain ones, so the header strip
                # showed a 5% daily limit while the engine (and the Risk page's rules
                # list, which reads /api/guardrails/status) enforced 2%.
                "max_daily_loss_pct":  settings.effective_max_daily_loss_pct,
                "max_weekly_loss_pct": settings.effective_max_weekly_loss_pct,
                "capital_pct_remaining": round(acct_value / settings.starting_capital, 4),
                **({"broker_error": broker_error} if broker_error else {}),
            }
        }
    except HTTPException:
        # The scope resolution above raises HTTPException(401) when auth is
        # on and the request carries no identity. HTTPException IS an
        # Exception, so without this the handler below would swallow the
        # refusal and answer with an empty, successful-looking payload —
        # a failed read wearing the costume of a safe value.
        raise
    except Exception as exc:
        return {"state": {"error": str(exc)}}


@router.get("/daily-pnl")
async def get_daily_pnl():
    """Today's realised P&L from closed trades."""
    try:
        async with AsyncSessionLocal() as session:
            today = date.today()
            daily_pnl = float((await session.execute(
                select(func.coalesce(func.sum(Trade.pnl), 0)).where(
                    and_(Trade.status == "closed", func.date(Trade.exit_date) == today)
                )
            )).scalar() or 0)

        daily_pnl_pct = round(daily_pnl / settings.starting_capital * 100, 4)
        return {
            "daily_pnl":     round(daily_pnl, 2),
            "daily_pnl_pct": daily_pnl_pct,
            "date":          today.isoformat(),
        }
    except Exception as exc:
        return {"daily_pnl": 0, "daily_pnl_pct": 0, "error": str(exc)}


@router.get("/approval/{trade_id}")
async def get_trade_approval(trade_id: str):
    """Check risk approval status for a trade."""
    try:
        from app.models.position import Position
        import uuid as _uuid
        async with AsyncSessionLocal() as session:
            pos = await session.get(Position, _uuid.UUID(trade_id))
        if pos:
            return {
                "trade_id": trade_id,
                "approved": pos.risk_approved,
                "flags":    pos.risk_flags or {},
            }
        return {"trade_id": trade_id, "approved": False, "reason": "not found"}
    except Exception as exc:
        return {"trade_id": trade_id, "approved": False, "error": str(exc)}


@router.get("/reconciliation/latest")
async def get_latest_reconciliation():
    """Return the most recent persisted reconciliation snapshot."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ReconciliationSnapshot)
            .order_by(ReconciliationSnapshot.checked_at.desc())
            .limit(1)
        )
        snapshot = result.scalar_one_or_none()

    return {
        "snapshot": _serialize_reconciliation_snapshot(snapshot) if snapshot else None
    }


@router.get("/reconciliation/history")
async def get_reconciliation_history(limit: int = 20):
    """Return recent reconciliation snapshots for operator review."""
    limit = max(1, min(limit, 100))
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ReconciliationSnapshot)
            .order_by(ReconciliationSnapshot.checked_at.desc())
            .limit(limit)
        )
        rows = result.scalars().all()

    return {
        "snapshots": [_serialize_reconciliation_snapshot(row) for row in rows]
    }


class AuthoritativeReconciliationRequest(BaseModel):
    expected_account: str | None = None
    # Optional operator attestation of the stop properties the broker read cannot show (see
    # services/protective_stop_attestation.py). Judged against THIS request's fresh snapshot; never stored.
    attestation: dict | None = None


@router.post("/reconciliation/authoritative", dependencies=[Depends(require_api_key_configured), Depends(rate_limit)])
async def authoritative_reconciliation(body: AuthoritativeReconciliationRequest):
    """Strictly read-only, whole-account snapshot judged by ``services.authoritative_reconciliation``.

    Operator-only: it uses the process-wide operator broker, so it requires the operator key (SECRET_KEY must be configured; the
    check is NOT skipped when it is empty) — a tenant session never holds that key. The expected paper account is a request BODY
    field, not a URL parameter, so it does not land in access logs, and the response carries only its last four characters. When
    RECONCILIATION_EXPECTED_ACCOUNT is set the account is pinned server-side (the activation profile) and a different one is
    refused; an unpinned deployment accepts the operator's account as an explicit diagnostic only.
    Needs no broker write permission and sends only allowlisted read messages. `authoritative: false` (with reasons) means the
    answer is UNKNOWN, never flat.
    """
    from app.broker.broker_factory import get_broker
    from app.core.config import settings
    from app.services.authoritative_reconciliation import is_paper_account, take_and_assess

    pinned = (settings.reconciliation_expected_account or "").strip()
    if pinned and body.expected_account not in (None, pinned):
        raise HTTPException(status_code=422, detail={"error_code": "expected_account_differs_from_the_pinned_account"})
    expected = pinned or body.expected_account
    if not is_paper_account(expected):
        raise HTTPException(status_code=422, detail={"error_code": "expected_account_must_be_a_paper_account"})
    from app.services import protective_stop_attestation as psa
    from app.services.cutover_order_screen import screen
    verdict, snap = await take_and_assess(get_broker(), expected)
    out = verdict.as_dict()
    out["checklist"] = psa.checklist(snap, verdict, expected)
    out["protection"] = psa.verify(snap, verdict, expected, body.attestation, datetime.now(timezone.utc))
    out["order_screen"] = screen(snap, expected)              # the cutover gate's ``order_screen`` evidence; never raises
    if verdict.authoritative and snap is not None:
        out["positions_detail"] = [
            {"symbol": p["symbol"], "sec_type": p["sec_type"], "quantity": float(p["quantity"])}
            for p in snap["positions"] if float(p["quantity"]) != 0.0
        ]
        out["orders_detail"] = [
            {"symbol": o["symbol"], "sec_type": o["sec_type"], "action": o["action"], "order_type": o["order_type"],
             "remaining": float(o["remaining"]), "status": o["status"]}
            for o in snap["orders"] if o["status"] in ("PreSubmitted", "Submitted", "PendingSubmit", "PendingCancel", "ApiPending", "Inactive")
        ]
    return out


@router.post("/reconciliation/run", dependencies=[Depends(require_api_key), Depends(rate_limit)])
async def run_reconciliation(conn: HTTPConnection):
    """
    Force a fresh reconciliation against the caller's broker and persist it.

    Scoped to the caller, and the broker comes from the same place the scope
    does (`worker_scope.broker_for_scope`) rather than from the process
    singleton. Those two have to agree: reconciling the operator's broker
    against an organization's trades is the cross-tenant comparison step 6
    exists to remove, and doing it from a route is no safer than doing it on
    a timer.

    An organization with no reconcilable broker gets a 409 rather than a
    comparison against somebody else's account.
    """
    from app.core.database import AsyncSessionLocal as _Session
    from app.services.worker_scope import BrokerUnresolved, broker_for_scope

    async with _Session() as _db:
        org_id = await scope_or_401(_db, conn)
        try:
            scoped = await broker_for_scope(_db, org_id)
        except BrokerUnresolved as exc:
            raise HTTPException(409, f"No reconcilable broker for this account: {exc}")

    reconciler = PositionReconciler(scoped.broker, organization_id=org_id)
    try:
        result = await reconciler.reconcile_and_record(source="operator")
        return {
            "status": "clean" if not result.warnings else "warning",
            "result": {
                "clean": result.clean,
                "broker_position_count": result.broker_position_count,
                "db_open_trade_count": result.db_open_trade_count,
                "untracked_at_broker": result.untracked_at_broker,
                "phantom_in_db": result.phantom_in_db,
                "quantity_mismatches": result.quantity_mismatches,
                "direction_mismatch_tickers": result.direction_mismatch_tickers,
                "warnings": result.warnings,
                "checked_at": result.checked_at.isoformat(),
            },
        }
    except ReconciliationError as exc:
        return {
            "status": "error",
            "error": str(exc),
            "result": {
                "clean": False,
                "broker_position_count": exc.result.broker_position_count if exc.result else 0,
                "db_open_trade_count": exc.result.db_open_trade_count if exc.result else 0,
                "untracked_at_broker": exc.result.untracked_at_broker if exc.result else [],
                "phantom_in_db": exc.result.phantom_in_db if exc.result else [],
                "quantity_mismatches": exc.result.quantity_mismatches if exc.result else [],
                "direction_mismatch_tickers": (
                    exc.result.direction_mismatch_tickers if exc.result else []
                ),
                "warnings": exc.result.warnings if exc.result else [],
                "checked_at": exc.result.checked_at.isoformat() if exc.result else None,
            },
        }


@router.get("/kill-switch/status")
async def get_kill_switch_status():
    """Returns current kill switch state."""
    return kill_switch_service.status


def _already_engaged_body() -> dict:
    """The early return for a switch that is already engaged. With broker writes off it carries the same explicit warning as the
    first engage, because it too flattened and cancelled nothing."""
    body = {"status": "already_engaged", "detail": kill_switch_service.status}
    if not writes_enabled():
        body.update({
            "cancel_and_flatten": KILL_SWITCH_BROKER_ACTIONS_UNAVAILABLE,
            "broker_writes_enabled": False,
            "message": ("The kill switch is already engaged: new entries are halted. Broker cancellation and position flattening "
                        "are UNAVAILABLE on this deployment because broker writes are disabled; no order was cancelled and no "
                        "position was flattened."),
        })
    return body


def _entry_halt_only(result: dict) -> dict:
    """R1: broker writes are disabled, so the entry halt is set and persisted but cancel and flatten are unavailable. Say
    so explicitly; never the 'All orders cancelled and positions flattened' success message."""
    return {
        "status": "engaged_entry_halt_only",
        "message": ("Kill switch engaged: new entries are halted. Broker cancellation and position flattening are UNAVAILABLE on "
                    "this deployment because broker writes are disabled; no order was cancelled and no position was flattened."),
        "cancel_and_flatten": result.get("cancel_and_flatten"),
        "result": result,
    }


@router.post("/kill-switch/trigger", dependencies=[Depends(require_api_key_configured), Depends(rate_limit)])
async def trigger_kill_switch(
    reason: str = "manual",
):
    """
    FIX #11: Fully implemented kill switch.
    Cancels all open orders, flattens all positions, pauses scheduler.
    This is irreversible until manually reset via /kill-switch/reset.
    Requires X-Api-Key header matching SECRET_KEY.
    """
    if kill_switch_service.is_engaged:
        return _already_engaged_body()

    result = await kill_switch_service.engage(reason=reason)

    if not result.get("broker_writes_enabled", True) and not result.get("errors"):
        return _entry_halt_only(result)

    if result.get("errors"):
        # Kill switch ran but had partial errors — still engaged, log for review
        raise HTTPException(
            status_code=207,  # Multi-status
            detail={
                "message": "Kill switch engaged with errors — manual review required",
                "result": result,
            },
        )

    return {
        "status": "engaged",
        "message": "Kill switch engaged. All orders cancelled and positions flattened.",
        "result": result,
    }


@router.post("/kill-switch/engage")
async def engage_kill_switch_ui(reason: str = "manual_ui"):
    """
    Operator-facing kill switch for the dashboard (emergency stop button).

    Unlike /kill-switch/trigger (API-key protected, for external/programmatic
    callers), this path is protected by the app's own auth layer (nginx Basic
    Auth in front of the whole dashboard) so the authenticated operator can hit
    the button in an emergency without embedding the secret key in the browser.
    The UI requires hold-to-confirm friction to prevent accidental clicks.
    Same effect: cancel all orders, flatten positions, pause the scheduler.
    """
    if kill_switch_service.is_engaged:
        return _already_engaged_body()

    result = await kill_switch_service.engage(reason=reason)
    if not result.get("broker_writes_enabled", True) and not result.get("errors"):
        return _entry_halt_only(result)
    if result.get("errors"):
        raise HTTPException(
            status_code=207,
            detail={"message": "Kill switch engaged with errors — manual review required",
                    "result": result},
        )
    return {
        "status": "engaged",
        "message": "Kill switch engaged. All orders cancelled and positions flattened.",
        "result": result,
    }


@router.post("/kill-switch/reset")
async def reset_kill_switch(body: KillSwitchResetRequest):
    """
    Reset kill switch after manual review.
    Requires authorization_code matching KILL_SWITCH_RESET_CODE (server env).
    The code must never be embedded in the frontend bundle.
    """
    result = await kill_switch_service.reset(body.authorization_code)
    if not result.get("reset"):
        raise HTTPException(status_code=403, detail=result)
    return result


# ── Scenario / stress analysis + parametric VaR (Phase 2 Batch 4) ──────────────────
async def _fetch_spot(symbol: str) -> float:
    """Live last-price lookup via yfinance — same primitive already used by
    income_screener.py and unusual_activity.py, wrapped for async use the
    same way main.py's _yf_bars wraps its own sync yfinance call."""
    import asyncio as _asyncio
    import yfinance as yf

    loop = _asyncio.get_running_loop()

    def _fetch():
        tk = yf.Ticker(symbol)
        try:
            return float(tk.fast_info["last_price"])
        except Exception:
            h = tk.history(period="1d")
            if h.empty:
                raise ValueError(f"no price data for {symbol}")
            return float(h["Close"].iloc[-1])

    return await loop.run_in_executor(None, _fetch)


def _trade_to_scenario_position(t, spot: float, spot_iv: float = 0.25) -> dict:
    """
    Turn a stored trade into a scenario position using its real live spot
    (caller resolves this per-underlying). IV/rate stay flat for options —
    real per-position IV needs a live options-chain lookup, deliberately
    deferred (same reasoning as Alerts' unwired iv_rank/iv_percentile).

    spread_type is "equity_long"/"equity_short" for equity trades, or
    "call"/"put" for options — never a strategy name (that's t.strategy).
    Same equity-vs-option detection convention as position_risk_dollars()
    in portfolio_engine.py.
    """
    spread_type = (getattr(t, "spread_type", "") or "").lower()
    is_equity = (getattr(t, "strategy", "") == "equity") or spread_type.startswith("equity")
    qty = int(t.quantity or 1)

    if is_equity:
        # Direction lives in the string, not quantity sign — same
        # convention trade_recorder.py/trade_desk.py/main.py already use.
        signed = -qty if spread_type == "equity_short" else qty
        return {
            "symbol": t.underlying, "kind": "equity",
            "spot": spot, "quantity": signed, "multiplier": 1,
        }

    # Options: spread_type is "call"/"put" here, not a strategy-name
    # string — this short/long derivation is a pre-existing approximation
    # (single synthetic leg from short_strike only) left unchanged.
    short = spread_type.startswith(("bull_put", "bear_call", "iron"))
    signed = -qty if short else qty
    strike = float(t.short_strike or 0) or 100.0
    option_type = "call" if spread_type.startswith("c") else "put"
    from datetime import date as _date
    dte = max(0, (t.expiration - _date.today()).days) if t.expiration else 0
    return {
        "symbol": t.underlying, "kind": "option",
        "option_type": option_type,
        "spot": spot, "strike": strike, "dte_days": dte,
        "iv": spot_iv, "r": 0.04, "quantity": signed, "multiplier": 100,
    }


@router.get("/scenarios")
async def get_scenarios(conn: HTTPConnection):
    """Stress the caller's open book under the standard shock set."""
    import asyncio

    from app.services import spot_price_cache
    from app.services.scenario_engine import run_all

    try:
        async with AsyncSessionLocal() as session:
            org_id = await scope_or_401(session, conn)
            open_trades = (await session.execute(
                select(Trade).where(owned_by(org_id), Trade.status == "open")
            )).scalars().all()

        underlyings = sorted({t.underlying for t in open_trades})
        excluded_symbols: list[dict] = []
        sem = asyncio.Semaphore(5)

        async def _resolve(symbol: str):
            async with sem:
                try:
                    spot, _status = await spot_price_cache.get_spot(
                        symbol, lambda: _fetch_spot(symbol)
                    )
                    return symbol, spot
                except Exception as exc:
                    excluded_symbols.append({"ticker": symbol, "reason": f"spot unavailable: {exc}"})
                    return symbol, None

        resolved = await asyncio.gather(*(_resolve(u) for u in underlyings))
        spot_by_underlying = {sym: spot for sym, spot in resolved if spot is not None}

        positions = [
            _trade_to_scenario_position(t, spot_by_underlying[t.underlying])
            for t in open_trades if t.underlying in spot_by_underlying
        ]
        result = run_all(positions, capital=settings.starting_capital)
        result["excluded_symbols"] = excluded_symbols
        return result
    except HTTPException:
        # The scope resolution above raises HTTPException(401) when auth is
        # on and the request carries no identity. HTTPException IS an
        # Exception, so without this the handler below would swallow the
        # refusal and answer with an empty, successful-looking payload —
        # a failed read wearing the costume of a safe value.
        raise
    except Exception as exc:
        return {"error": str(exc), "scenarios": [], "worst_scenario": None, "worst_pnl": 0.0}


@router.get("/var")
async def get_var(confidence: float = 0.95, horizon_days: int = 1):
    """Parametric (delta-vega-normal) portfolio VaR / Expected Shortfall."""
    from app.services import spot_price_cache
    from app.services.portfolio_risk_sim import portfolio_var

    net_delta = net_vega = 0.0
    vol = 0.18
    try:
        from app.main import _greeks_tracker, _current_regime
        if _greeks_tracker:
            net_delta = _greeks_tracker.net_delta() * 100.0   # contract → share-delta
            net_vega = _greeks_tracker.net_vega() * 100.0
        feat = getattr(_current_regime, "features_used", None)
        if feat:
            vol = max(0.05, float(getattr(feat, "vix", 18.0)) / 100.0)
    except Exception:
        pass

    try:
        from app.broker.broker_factory import get_broker
        from app.broker.ibkr_coordinator import Priority, ibkr_coordinator
        acct = await ibkr_coordinator.submit(
            Priority.P0, get_broker().get_account_summary, key="account_summary", req_type="ACCOUNT_SUMMARY", timeout=ACCOUNT_SUMMARY_TIMEOUT_SECONDS,
        )
        pv = float(acct.net_liquidation)
    except Exception:
        pv = settings.starting_capital

    try:
        spot, spot_status = await spot_price_cache.get_spot("SPY", lambda: _fetch_spot("SPY"))
    except Exception as exc:
        return {
            "available": False, "reason": f"spot price unavailable: {exc}",
            "confidence": confidence, "horizon_days": horizon_days,
            "var": None, "expected_shortfall": None, "var_pct": None, "es_pct": None,
        }

    result = portfolio_var(net_delta, net_vega, spot, vol, pv,
                            confidence=confidence, horizon_days=horizon_days)
    return {
        "available": True, "spot_price": spot, "spot_source": "SPY",
        "spot_data_status": spot_status, **result,
    }


@router.get("/margin")
async def get_margin():
    """
    Margin utilization / buying-power-reduction status from broker figures.

    Returns the margin monitor's status (ok/warn/critical) plus the raw figures.
    `available: false` when the broker doesn't report margin (e.g. disconnected).
    """
    from app.services.margin_monitor import evaluate_margin

    try:
        from app.broker.broker_factory import get_broker
        from app.broker.ibkr_coordinator import Priority, ibkr_coordinator
        acct = await ibkr_coordinator.submit(
            Priority.P0, get_broker().get_account_summary, key="account_summary", req_type="ACCOUNT_SUMMARY", timeout=ACCOUNT_SUMMARY_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        return {"available": False, "reason": str(exc)}

    if acct.maintenance_margin is None:
        return {"available": False, "reason": "broker did not report margin figures"}

    status = evaluate_margin(
        net_liquidation=float(acct.net_liquidation or 0),
        maintenance_margin=float(acct.maintenance_margin or 0),
        excess_liquidity=float(acct.excess_liquidity or 0),
        buying_power=float(acct.buying_power or 0),
        init_margin=float(acct.init_margin or 0),
        warn_pct=settings.margin_warn_pct,
        critical_pct=settings.margin_critical_pct,
    )
    # Age travels with the figures. The utilization number reads as a live
    # measurement whether or not it still is one, so the reader needs the
    # clock alongside it to tell a current 57% from a 57% that stopped
    # updating an hour ago.
    return {
        "available": True,
        **status.to_dict(),
        "data_age_seconds": acct.data_age_seconds,
        "is_stale": acct.is_stale,
    }


@router.get("/reconciliation")
async def get_reconciliation(conn: HTTPConnection):
    """
    Broker-vs-DB position reconciliation status (non-raising).

    Surfaces untracked broker positions (held at broker, no OlbosTrade record),
    DB phantoms (open in DB, not at broker), and quantity mismatches so the UI
    can flag a "needs reconcile" state without halting trading.
    """
    from app.core.database import AsyncSessionLocal as _Session
    from app.services.position_reconciler import PositionReconciler
    from app.services.worker_scope import BrokerUnresolved, broker_for_scope

    async with _Session() as _db:
        org_id = await scope_or_401(_db, conn)
        try:
            scoped = await broker_for_scope(_db, org_id)
        except BrokerUnresolved as exc:
            # Non-raising route: report the gap instead of 409-ing a status
            # panel. "We cannot check" must not render as "clean".
            return {
                "clean": False, "broker_position_count": 0,
                "db_open_trade_count": 0, "untracked_at_broker": [],
                "phantom_in_db": [], "warnings": [f"broker_unresolved: {exc}"],
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }

    res = await PositionReconciler(scoped.broker, organization_id=org_id).check()
    return {
        "clean":                 res.clean,
        "broker_position_count": res.broker_position_count,
        "db_open_trade_count":   res.db_open_trade_count,
        "untracked_at_broker":   res.untracked_at_broker,
        "phantom_in_db":         res.phantom_in_db,
        "direction_mismatch_tickers": res.direction_mismatch_tickers,
        "warnings":              res.warnings,
        "checked_at":            res.checked_at.isoformat(),
    }
