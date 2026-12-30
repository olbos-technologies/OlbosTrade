"""
Journal routes — CRUD wired to journal_entries DB table + analytics via JournalAnalytics.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from starlette.requests import HTTPConnection

from app.core.database import AsyncSessionLocal
from app.models.journal_entry import JournalEntry
from app.models.manual_trade import ManualTrade
from app.models.trade import Trade
from app.services.journal_service import JournalAnalytics, JournalEntryOut
from app.services.organization_service import owner_scope

router = APIRouter()
_analytics = JournalAnalytics()


def _owned_by(org_id, table=JournalEntry):
    """Filter restricting a query to one owner's entries, or to the trades they typed (`table=ManualTrade`).

    `org_id is None` is the single-operator scope and matches the rows
    migration 0039 left unattributed — NOT every row. Writing this as "no
    filter when None" is the shared query these routes used to be.
    """
    if org_id is None:
        return table.organization_id.is_(None)
    return table.organization_id == org_id


def _owned_by_trade(org_id):
    """`trade_scope.owned_by`, re-exported so the two filters stay adjacent.

    Journal entries and trades are separate tables with separate ownership
    columns (migrations 0039 and 0041) and separate filters. This alias exists
    so a reader of this module sees which of the two each query uses, instead
    of one bare `owned_by` that could plausibly be either.
    """
    from app.services.trade_scope import owned_by

    return owned_by(org_id)


async def _own_trades(session, org_id, trade_ids) -> dict:
    """{id: Trade} for those of `trade_ids` that belong to this owner. An entry may name any id, so this is where another owner's
    trade stops."""
    ids = [t for t in trade_ids if t]
    if not ids:
        return {}
    rows = (await session.execute(select(Trade).where(_owned_by_trade(org_id), Trade.id.in_(ids)))).scalars().all()
    return {t.id: t for t in rows}


async def _own_manual(session, org_id, entry_ids) -> dict:
    """{entry id: ManualTrade} for those entries that were added by hand by this owner."""
    if not entry_ids:
        return {}
    rows = (await session.execute(
        select(ManualTrade).where(_owned_by(org_id, ManualTrade), ManualTrade.journal_entry_id.in_(entry_ids)))).scalars().all()
    return {m.journal_entry_id: m for m in rows}


async def _scope(session, conn: HTTPConnection):
    """Resolve the caller's scope, turning a missing identity into a 401."""
    try:
        return await owner_scope(session, conn)
    except PermissionError:
        raise HTTPException(401, "Not authenticated")


def _to_out(e: JournalEntry, trade: Optional[Trade] = None, manual: Optional[ManualTrade] = None) -> JournalEntryOut:
    out = _entry_out(e, None if manual else trade)
    if manual:
        out.underlying, out.strategy = manual.symbol, f"{manual.side}_{manual.kind}"
        out.entry_date, out.exit_date = manual.opened_on, manual.closed_on
        out.pnl = None if manual.pnl is None else float(manual.pnl.quantize(Decimal("0.01"), ROUND_HALF_UP))
        # Numbers as text, so that a form shows back exactly what was typed.
        amount = lambda v: None if v is None else format(v.normalize(), "f")            # noqa: E731
        out.manual = {
            "symbol": manual.symbol, "kind": manual.kind, "contract": manual.contract, "side": manual.side,
            "quantity": amount(manual.quantity), "entry_price": amount(manual.entry_price), "exit_price": amount(manual.exit_price),
            "fees": amount(manual.fees), "opened_on": manual.opened_on, "closed_on": manual.closed_on,
        }
    return out


def _entry_out(e: JournalEntry, trade: Optional[Trade]) -> JournalEntryOut:
    return JournalEntryOut(
        id=str(e.id),
        trade_id=str(e.trade_id) if e.trade_id else None,
        strategy=trade.strategy if trade else None,
        underlying=trade.underlying if trade else None,
        pre_trade_thesis=e.pre_trade_thesis or "",
        confidence_level=e.confidence_level or 3,
        market_context=e.market_context or "",
        post_trade_notes=e.post_trade_notes,
        followed_rules=e.followed_rules,
        exit_felt_right=e.exit_felt_right,
        tags=e.tags or [],
        loss_category=e.loss_category,
        mistake_tags=e.mistake_tags or [],
        pnl=float(trade.pnl) if (trade and trade.pnl is not None) else None,
        mfe=float(trade.mfe) if (trade and trade.mfe is not None) else None,
        mae=float(trade.mae) if (trade and trade.mae is not None) else None,
        signal_score=float(trade.signal_score) if (trade and trade.signal_score is not None) else None,
        entry_date=e.created_at.date() if e.created_at else date.today(),
        exit_date=trade.exit_date.date() if (trade and trade.exit_date) else None,
    )


async def _load_all(conn: HTTPConnection) -> list[JournalEntryOut]:
    async with AsyncSessionLocal() as session:
        org_id = await _scope(session, conn)
        entries = (await session.execute(
            select(JournalEntry)
            .where(_owned_by(org_id))
            .order_by(JournalEntry.created_at.desc())
        )).scalars().all()
        trade_ids = [e.trade_id for e in entries if e.trade_id]
        trade_map: dict = {}
        if trade_ids:
            # Scoped as well as filtered by id. Today this changes nothing —
            # you only reach a trade id through a journal entry you own, which
            # the query above already scoped — but it is the unscoped read
            # sitting inside a scoped route that Batch E's own analysis
            # flagged: it becomes a leak the moment anyone adds a trade-first
            # query here, and that future reader has no reason to notice.
            rows = (await session.execute(
                select(Trade).where(_owned_by_trade(org_id), Trade.id.in_(trade_ids))
            )).scalars().all()
            trade_map = {t.id: t for t in rows}
        manual = await _own_manual(session, org_id, [e.id for e in entries])
    return [_to_out(e, trade_map.get(e.trade_id), manual.get(e.id)) for e in entries]


class JournalEntryIn(BaseModel):
    trade_id:         Optional[str] = None
    pre_trade_thesis: str
    confidence_level: int
    market_context:   str

class JournalEntryPatch(BaseModel):
    post_trade_notes: Optional[str]       = None
    followed_rules:   Optional[bool]      = None
    exit_felt_right:  Optional[bool]      = None
    tags:             Optional[list[str]] = None
    loss_category:    Optional[str]       = None
    mistake_tags:     Optional[list[str]] = None


MAX_MANUAL_TRADES = 5000                    # per owner: far above real use, and a bound on what one account can store

Price = Annotated[Decimal, Field(ge=0, le=10_000_000, max_digits=14, decimal_places=6)]


class ManualTradeIn(BaseModel):
    """One trade as its owner remembers it. Nothing here is sent to a broker or seen by the desk."""
    model_config = ConfigDict(extra="forbid")

    symbol: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9.^=:-]{1,20}$")]
    kind: Literal["stock", "option"] = "stock"
    contract: Optional[Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]] = None
    side: Literal["long", "short"] = "long"
    quantity: Annotated[Decimal, Field(gt=0, le=1_000_000_000, max_digits=16, decimal_places=6)]
    entry_price: Annotated[Price, Field(gt=0)]
    exit_price: Optional[Price] = None
    fees: Annotated[Decimal, Field(ge=0, le=1_000_000, max_digits=11, decimal_places=4)] = Decimal(0)
    opened_on: date
    closed_on: Optional[date] = None

    @model_validator(mode="after")
    def _makes_sense(self):
        # A day ahead of UTC is still today somewhere.
        latest = datetime.now(timezone.utc).date() + timedelta(days=1)
        if self.opened_on.year < 1970 or self.opened_on > latest or (self.closed_on and self.closed_on > latest):
            raise ValueError("Dates cannot be in the future.")
        if (self.closed_on is None) != (self.exit_price is None):
            raise ValueError("A closed trade needs both an exit price and a closing date.")
        if self.closed_on and self.closed_on < self.opened_on:
            raise ValueError("The closing date is before the opening date.")
        if self.kind == "stock":
            self.contract = None
        return self


class NewManualTrade(ManualTradeIn):
    # Made once per form. The answer to a save can be lost after the trade was stored, and the person then presses Save again.
    key: uuid.UUID
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)] = ""


async def _own_manual_entry(session, org_id, entry_id: str) -> tuple[JournalEntry, ManualTrade]:
    """404 for anything that is not this owner's own typed trade, including an entry the desk recorded."""
    try:
        uid = uuid.UUID(entry_id)
    except ValueError:
        raise HTTPException(400, "Invalid UUID")
    row = (await session.execute(
        select(JournalEntry, ManualTrade).join(ManualTrade, ManualTrade.journal_entry_id == JournalEntry.id)
        .where(JournalEntry.id == uid, _owned_by(org_id), _owned_by(org_id, ManualTrade)))).first()
    if row is None:
        raise HTTPException(404, "Trade not found")
    return row


@router.post("/trades", status_code=201)
async def add_manual_trade(body: NewManualTrade, conn: HTTPConnection):
    async with AsyncSessionLocal() as session:
        org_id = await _scope(session, conn)
        # Worked out from the owner as well, so one person's key can neither meet nor reveal another's entry.
        entry_id = uuid.uuid5(body.key, str(org_id))
        if await session.get(ManualTrade, entry_id):
            return await _write_manual_trade(session, org_id, entry_id, body)
        held = (await session.execute(select(func.count()).select_from(ManualTrade).where(_owned_by(org_id, ManualTrade)))).scalar() or 0
        if held >= MAX_MANUAL_TRADES:
            raise HTTPException(409, f"Your journal holds {MAX_MANUAL_TRADES:,} trades, which is the most it can keep.")
        entry = JournalEntry(id=entry_id, organization_id=org_id, post_trade_notes=body.notes or None)
        try:
            session.add(entry)
            await session.flush()
            trade = ManualTrade(journal_entry_id=entry.id, organization_id=org_id, **body.model_dump(exclude={"notes", "key"}))
            session.add(trade)
            await session.commit()
        except IntegrityError:                                  # the same form, saved twice at the same moment
            await session.rollback()
            return await _write_manual_trade(session, org_id, entry_id, body)
        await session.refresh(entry)
        await session.refresh(trade)
    return {"entry": _to_out(entry, None, trade).__dict__}


async def _write_manual_trade(session, org_id, entry_id: uuid.UUID, body: ManualTradeIn) -> dict:
    """What the form says now replaces what is stored, for a change and for a repeated first save alike."""
    entry, trade = await _own_manual_entry(session, org_id, str(entry_id))
    values = body.model_dump(exclude={"key"})
    if "notes" in values:
        entry.post_trade_notes = values.pop("notes") or None
    for name, value in values.items():
        setattr(trade, name, value)
    await session.commit()
    await session.refresh(entry)
    await session.refresh(trade)
    return {"entry": _to_out(entry, None, trade).__dict__}


@router.put("/trades/{entry_id}")
async def change_manual_trade(entry_id: str, body: ManualTradeIn, conn: HTTPConnection):
    async with AsyncSessionLocal() as session:
        org_id = await _scope(session, conn)
        entry, _trade = await _own_manual_entry(session, org_id, entry_id)
        return await _write_manual_trade(session, org_id, entry.id, body)


@router.delete("/trades/{entry_id}")
async def delete_manual_trade(entry_id: str, conn: HTTPConnection):
    """Only what was typed in. The desk's own record of a trade cannot be deleted from here."""
    async with AsyncSessionLocal() as session:
        org_id = await _scope(session, conn)
        entry, _trade = await _own_manual_entry(session, org_id, entry_id)
        await session.delete(entry)                             # the typed trade goes with it
        await session.commit()
    return {"deleted": True}


@router.post("/entry", status_code=201)
async def create_entry(entry: JournalEntryIn, conn: HTTPConnection):
    trade_uuid = None
    if entry.trade_id:
        try:
            trade_uuid = uuid.UUID(entry.trade_id)
        except ValueError:
            raise HTTPException(400, "Invalid trade_id UUID")
    async with AsyncSessionLocal() as session:
        org_id = await _scope(session, conn)
        if trade_uuid and not await _own_trades(session, org_id, [trade_uuid]):
            raise HTTPException(404, "Trade not found")       # the same answer whether it is somebody else's or does not exist
        row = JournalEntry(
            id=uuid.uuid4(), trade_id=trade_uuid,
            organization_id=org_id,
            pre_trade_thesis=entry.pre_trade_thesis,
            confidence_level=max(1, min(5, entry.confidence_level)),
            market_context=entry.market_context,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return {"created": True, "id": str(row.id)}


@router.get("/entries")
async def list_entries(conn: HTTPConnection, limit: int = Query(50, le=500), offset: int = Query(0)):
    try:
        async with AsyncSessionLocal() as session:
            org_id = await _scope(session, conn)
            rows = (await session.execute(
                select(JournalEntry).where(_owned_by(org_id))
                .order_by(JournalEntry.created_at.desc()).offset(offset).limit(limit)
            )).scalars().all()
            total = (await session.execute(
                select(func.count(JournalEntry.id)).where(_owned_by(org_id))
            )).scalar() or 0
            trade_map = await _own_trades(session, org_id, [r.trade_id for r in rows])
            manual = await _own_manual(session, org_id, [r.id for r in rows])
        return {"entries": [_to_out(r, trade_map.get(r.trade_id), manual.get(r.id)).__dict__ for r in rows], "total": total}
    except HTTPException:
        # An auth or scope failure is not an empty journal. Swallowing it into
        # {"entries": [], "error": ...} renders "you are not allowed to see
        # this" as "you have nothing", which reads as a safe value and is not
        # one.
        raise
    except Exception as exc:
        return {"entries": [], "total": 0, "error": str(exc)}


@router.get("/analytics/tags")
async def get_tag_performance(conn: HTTPConnection):
    entries = await _load_all(conn)
    if not entries:
        return {"tag_performance": [], "message": "No journal entries yet."}
    return {"tag_performance": [p.__dict__ for p in _analytics.tag_performance(entries)]}


@router.get("/analytics/mistakes")
async def get_mistake_frequency(conn: HTTPConnection):
    entries = await _load_all(conn)
    if not entries:
        return {"mistakes": {}, "message": "No journal entries yet."}
    return {"mistakes": _analytics.mistake_frequency(entries)}


@router.get("/analytics/rule-breach-impact")
async def get_rule_breach_impact(conn: HTTPConnection):
    entries = await _load_all(conn)
    if not [e for e in entries if e.followed_rules is not None]:
        return {"impact": None, "message": "No entries with followed_rules data yet."}
    return {"impact": _analytics.rule_breach_impact(entries).__dict__}


@router.get("/review/monthly/{month}")
async def get_monthly_review(month: str, conn: HTTPConnection):
    from app.api.access import is_customer
    entries = await _load_all(conn)
    return {"month": month, "review": _analytics.generate_monthly_review(entries, month, for_customer=await is_customer(conn)).__dict__}


@router.get("/{entry_id}")
async def get_entry(entry_id: str, conn: HTTPConnection):
    try:
        uid = uuid.UUID(entry_id)
    except ValueError:
        raise HTTPException(400, "Invalid UUID")
    async with AsyncSessionLocal() as session:
        org_id = await _scope(session, conn)
        # Ownership is part of the lookup, not a check afterwards. Another
        # organization's id must answer exactly as a nonexistent one does —
        # 404, never 403 — or the response confirms the row exists.
        row = (await session.execute(
            select(JournalEntry).where(JournalEntry.id == uid, _owned_by(org_id))
        )).scalar_one_or_none()
        if not row:
            row = (await session.execute(
                select(JournalEntry).where(JournalEntry.trade_id == uid, _owned_by(org_id))
            )).scalar_one_or_none()
        if not row:
            raise HTTPException(404, "Journal entry not found")
        trade = (await _own_trades(session, org_id, [row.trade_id])).get(row.trade_id)
        manual = (await _own_manual(session, org_id, [row.id])).get(row.id)
    return {"entry": _to_out(row, trade, manual).__dict__}


@router.put("/{entry_id}")
async def update_entry(entry_id: str, patch: JournalEntryPatch, conn: HTTPConnection):
    try:
        uid = uuid.UUID(entry_id)
    except ValueError:
        raise HTTPException(400, "Invalid UUID")
    async with AsyncSessionLocal() as session:
        org_id = await _scope(session, conn)
        row = (await session.execute(
            select(JournalEntry).where(JournalEntry.id == uid, _owned_by(org_id))
        )).scalar_one_or_none()
        if not row:
            raise HTTPException(404, "Journal entry not found")
        if patch.post_trade_notes is not None: row.post_trade_notes = patch.post_trade_notes
        if patch.followed_rules   is not None: row.followed_rules   = patch.followed_rules
        if patch.exit_felt_right  is not None: row.exit_felt_right  = patch.exit_felt_right
        if patch.tags             is not None: row.tags             = patch.tags
        if patch.loss_category    is not None: row.loss_category    = patch.loss_category
        if patch.mistake_tags     is not None: row.mistake_tags     = patch.mistake_tags
        await session.commit()
        await session.refresh(row)
        trade = (await _own_trades(session, org_id, [row.trade_id])).get(row.trade_id)
        manual = (await _own_manual(session, org_id, [row.id])).get(row.id)
    return {"updated": True, "entry": _to_out(row, trade, manual).__dict__}
