"""Select an opening baseline from synthetic ledger headers visible at a cutoff."""
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from app.services.brokerage_declared_coverage import _require_utc


@dataclass(frozen=True)
class BaselineHeader:
    id: UUID
    organization_id: UUID
    brokerage_account_id: UUID
    effective_at: datetime
    recorded_at: datetime
    version: int
    supersedes_id: UUID | None
    sealed: bool


@dataclass(frozen=True)
class OpeningBaseline:
    status: Literal["selected", "missing", "unsealed", "invalid_chain"]
    header: BaselineHeader | None = None


def select_opening_baseline(
    *,
    organization_id: UUID,
    brokerage_account_id: UUID,
    opening_at: datetime,
    cutoff: datetime,
    headers: tuple[BaselineHeader, ...],
) -> OpeningBaseline:
    """Select a sealed, contiguous revision chain at the exact opening boundary."""
    _require_utc(opening_at)
    _require_utc(cutoff)
    if cutoff < opening_at:
        raise ValueError("baseline cutoff cannot predate the opening boundary")

    visible = []
    for header in headers:
        if (header.organization_id, header.brokerage_account_id) != (
            organization_id, brokerage_account_id
        ):
            continue
        _require_utc(header.effective_at)
        if header.effective_at != opening_at:
            continue
        _require_utc(header.recorded_at)
        if header.recorded_at <= cutoff:
            visible.append(header)

    if not visible:
        return OpeningBaseline("missing")

    previous = None
    seen = set()
    for version, header in enumerate(sorted(visible, key=lambda row: row.version), 1):
        if (
            header.id in seen
            or header.version != version
            or header.supersedes_id != (previous.id if previous else None)
            or header.recorded_at < (previous.recorded_at if previous else opening_at)
        ):
            return OpeningBaseline("invalid_chain")
        if not header.sealed:
            return OpeningBaseline("unsealed")
        seen.add(header.id)
        previous = header
    return OpeningBaseline("selected", previous)
