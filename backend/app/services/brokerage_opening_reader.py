"""Read synthetic opening baseline evidence without changing ledger state."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.brokerage_financial_ledger import baselines, cash, positions
from app.services.brokerage_opening_baseline import (
    BaselineHeader,
    OpeningBaseline,
    select_opening_baseline,
)


@dataclass(frozen=True)
class OpeningEvidence:
    selection: OpeningBaseline
    cash: dict[tuple[str, str], Decimal]
    positions: dict[UUID, Decimal]


async def read_opening_evidence(
    session: AsyncSession,
    *,
    organization_id: UUID,
    brokerage_account_id: UUID,
    opening_at: datetime,
    cutoff: datetime,
) -> OpeningEvidence:
    """Return only recorded amounts. A missing key represents unknown evidence."""
    criteria = dict(
        organization_id=organization_id,
        brokerage_account_id=brokerage_account_id,
        opening_at=opening_at,
        cutoff=cutoff,
    )
    # Validate the time inputs before issuing a database query.
    select_opening_baseline(**criteria, headers=())
    rows = await session.execute(
        select(
            baselines.c.id,
            baselines.c.organization_id,
            baselines.c.brokerage_account_id,
            baselines.c.effective_at,
            baselines.c.recorded_at,
            baselines.c.baseline_version.label("version"),
            baselines.c.supersedes_baseline_id.label("supersedes_id"),
            baselines.c.sealed,
        ).where(
            baselines.c.organization_id == organization_id,
            baselines.c.brokerage_account_id == brokerage_account_id,
            baselines.c.effective_at == opening_at,
            baselines.c.recorded_at <= cutoff,
        )
    )
    selected = select_opening_baseline(
        **criteria, headers=tuple(BaselineHeader(**row) for row in rows.mappings())
    )
    if selected.header is None:
        return OpeningEvidence(selected, {}, {})

    # Sealed children cannot change between the header and line reads.
    baseline_id = selected.header.id
    cash_rows = await session.execute(
        select(cash.c.currency, cash.c.balance_category, cash.c.signed_amount).where(
            cash.c.organization_id == organization_id,
            cash.c.brokerage_account_id == brokerage_account_id,
            cash.c.baseline_id == baseline_id,
        )
    )
    position_rows = await session.execute(
        select(positions.c.instrument_id, positions.c.signed_quantity).where(
            positions.c.organization_id == organization_id,
            positions.c.brokerage_account_id == brokerage_account_id,
            positions.c.baseline_id == baseline_id,
        )
    )
    return OpeningEvidence(
        selected,
        {(currency, category): amount for currency, category, amount in cash_rows},
        {instrument: quantity for instrument, quantity in position_rows},
    )
