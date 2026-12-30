"""
A trade somebody typed into their journal.

Its own table, and never `trades`: positions, limits, reconciliation, stops and the scorecard all read `trades` as what the desk holds at the
broker. A typed entry must not be able to reach any of them, so it is stored where none of them look. It hangs off one journal entry, which
carries the notes and tags.
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Date, ForeignKey, Numeric, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ManualTrade(Base):
    __tablename__ = "manual_trades"
    __table_args__ = (
        CheckConstraint("side IN ('long','short') AND kind IN ('stock','option')", name="ck_manual_trades_choice"),
        CheckConstraint("quantity > 0 AND entry_price > 0 AND fees >= 0 AND (exit_price IS NULL OR exit_price >= 0)", name="ck_manual_trades_amounts"),
        CheckConstraint("(closed_on IS NULL) = (exit_price IS NULL) AND (closed_on IS NULL OR closed_on >= opened_on)", name="ck_manual_trades_closing"),
    )

    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="CASCADE"), primary_key=True)
    # The owner, repeated from the entry so that reading a trade never depends on a join being written correctly. NULL: sign-in is off.
    organization_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    kind: Mapped[str] = mapped_column(String(6), nullable=False)
    contract: Mapped[Optional[str]] = mapped_column(String(60), nullable=True, comment="which option, in the owner's words")
    side: Mapped[str] = mapped_column(String(5), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    exit_price: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 6), nullable=True)
    fees: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal(0))
    opened_on: Mapped[date] = mapped_column(Date, nullable=False)
    closed_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    @property
    def pnl(self) -> Optional[Decimal]:
        """After fees. None while the trade is open: an unknown result is never shown as zero."""
        if self.exit_price is None:
            return None
        move = (self.exit_price - self.entry_price) * (1 if self.side == "long" else -1)
        return move * self.quantity * (100 if self.kind == "option" else 1) - self.fees
