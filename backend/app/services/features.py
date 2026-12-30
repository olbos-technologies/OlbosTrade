"""
What each plan includes, and what may be offered to customers at all. The one place that decides both.

Three separate questions stand between a customer and a feature, and a yes to one never answers another:

1. Plan. Does the customer's plan include it (`plan`)? Paying more opens more.
2. Approval. May it be offered to customers yet? A feature with `needs_approval` stays closed on every plan until its key is in APPROVED.
   Payment, a plan changed by hand and the operator key do not open it.
3. Ownership. Whose data is it? Not decided here: each handler filters by the caller, and app/api/access.py keeps the operator's desk closed.

`routes` is everything the feature opens. A feature with no routes is not built for customers, so approval alone cannot open it: the live
signal lists, for one, are sized from the operator's account. Build the customer's own version first and list its routes here.

APPROVED is code rather than a setting on purpose. Opening one of these is the owner's decision, made after the legal and brokerage approvals
it needs, and it should leave a reviewed change behind, not a switch somebody can flip.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.models.user import TIER_ELITE, TIER_FREE, TIER_PRO, TIERS

APPROVED: frozenset[str] = frozenset()

OPEN, LATER = "open", "later"


@dataclass(frozen=True)
class Feature:
    key: str
    plan: str
    routes: frozenset[str] = frozenset()
    needs_approval: bool = False


def _feature(key: str, plan: str, *routes: str, needs_approval: bool = False) -> Feature:
    return Feature(key, plan, frozenset(routes), needs_approval)


FEATURES: tuple[Feature, ...] = (
    # ── Free ──
    _feature("account", TIER_FREE,
             "GET /api/auth/me", "POST /api/auth/password", "GET /api/auth/sessions", "POST /api/auth/sessions/{session_id}/revoke"),
    _feature("market_overview", TIER_FREE,
             "GET /api/market/status", "GET /api/market/snapshot/{symbol}", "GET /api/market/regime", "GET /api/market/sector-rotation",
             "GET /api/market/iv-rank/{symbol}", "GET /api/intel/calendar"),
    _feature("charts", TIER_FREE, "GET /api/equity/chart/{ticker}"),
    _feature("news", TIER_FREE,
             "GET /api/intel/classify/{symbol}", "GET /api/intel/data-quality/{symbol}", "GET /api/intel/filings/{symbol}",
             "GET /api/intel/insider/{symbol}", "GET /api/intel/news/{symbol}", "GET /api/intel/why-moving/{symbol}"),
    _feature("journal", TIER_FREE,
             "GET /api/journal/entries", "POST /api/journal/entry", "GET /api/journal/{entry_id}", "PUT /api/journal/{entry_id}",
             "GET /api/journal/review/monthly/{month}", "GET /api/journal/analytics/mistakes", "GET /api/journal/analytics/rule-breach-impact",
             "GET /api/journal/analytics/tags",
             "POST /api/journal/trades", "PUT /api/journal/trades/{entry_id}", "DELETE /api/journal/trades/{entry_id}"),
    _feature("daily_signals", TIER_FREE, "GET /api/signals/calendar", needs_approval=True),
    # ── Pro ──
    _feature("performance", TIER_PRO,
             "GET /api/analytics/by-mode", "GET /api/analytics/mode/{mode_name}", "GET /api/analytics/performance",
             "GET /api/analytics/signal-score-impact", "GET /api/paper-trade/history"),
    _feature("unusual_options", TIER_PRO, "GET /api/options-flow", "GET /api/options-flow/summary"),
    _feature("scanners", TIER_PRO,
             "GET /api/chart/scanner", "GET /api/chart/confirmation/{symbol}", "GET /api/chart/bias/{symbol}",
             "GET /api/chart/alignment/{symbol}", "GET /api/chart/structure/{symbol}", "GET /api/income-matrix",
             "GET /api/options-flow/recommendations", needs_approval=True),
    _feature("forecasts", TIER_PRO, "GET /api/forecasts/symbols/{symbol}", needs_approval=True),
    _feature("live_signals", TIER_PRO, needs_approval=True),
    _feature("backtesting", TIER_PRO),
    # ── Elite ──
    _feature("broker", TIER_ELITE,
             "GET /api/brokers/connections", "POST /api/brokers/connections", "DELETE /api/brokers/connections/{connection_id}",
             "POST /api/brokers/connections/{connection_id}/verify", "GET /api/brokers/oauth/providers", "GET /api/brokers/oauth/connections",
             "GET /api/brokers/oauth/alpaca/callback", "POST /api/brokers/oauth/{provider}/start",
             "DELETE /api/brokers/oauth/connections/{grant_id}", "POST /api/brokers/oauth/connections/{grant_id}/snapshot",
             "POST /api/brokers/oauth/connections/{grant_id}/verify", needs_approval=True),
    _feature("portfolio_risk", TIER_ELITE),
    _feature("manual_trading", TIER_ELITE, needs_approval=True),
    _feature("copilot", TIER_ELITE, needs_approval=True),
    _feature("autopilot", TIER_ELITE, needs_approval=True),
    _feature("multi_broker", TIER_ELITE, needs_approval=True),
)

_RANK = {tier: rank for rank, tier in enumerate(TIERS)}


def offered(feature: Feature) -> bool:
    """Whether any customer can have it today, whatever they pay."""
    return bool(feature.routes) and (not feature.needs_approval or feature.key in APPROVED)


def state(feature: Feature, tier: Optional[str]) -> str:
    """OPEN, the plan it needs, or LATER. An unknown plan counts as Free: guessing up would hand out what was not paid for."""
    if not offered(feature):
        return LATER
    return OPEN if _RANK.get(tier or "", 0) >= _RANK[feature.plan] else feature.plan


def states(tier: Optional[str]) -> dict[str, str]:
    return {f.key: state(f, tier) for f in FEATURES}
