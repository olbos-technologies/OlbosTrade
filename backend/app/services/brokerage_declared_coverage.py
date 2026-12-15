"""Compute declared coverage over normalized synthetic evidence intervals."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID


def _require_utc(value: datetime) -> None:
    if value.utcoffset() != timedelta(0):
        raise ValueError("coverage timestamps must be UTC")


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        _require_utc(self.start)
        _require_utc(self.end)
        if self.start >= self.end:
            raise ValueError("coverage intervals must be nonempty and half-open")


@dataclass(frozen=True)
class CoverageEvidence:
    organization_id: UUID
    brokerage_account_id: UUID
    category: str
    interval: Interval
    source_id: UUID
    reviewed_at: datetime
    batch_status: str
    source_type: str
    limitations: str


@dataclass(frozen=True)
class CategoryCoverage:
    category: str
    gaps: tuple[Interval, ...]
    evidence: tuple[CoverageEvidence, ...]
    excluded: tuple[tuple[CoverageEvidence, str], ...]


def evaluate_declared_coverage(
    *,
    organization_id: UUID,
    brokerage_account_id: UUID,
    categories: tuple[str, ...],
    requested: Interval,
    cutoff: datetime,
    evidence: tuple[CoverageEvidence, ...],
) -> tuple[CategoryCoverage, ...]:
    """Evaluate normalized declarations visible at cutoff; gaps are unknown."""
    _require_utc(cutoff)
    if not categories or any(not category.strip() for category in categories):
        raise ValueError("at least one nonempty event category is required")
    if len(set(categories)) != len(categories):
        raise ValueError("event categories must be distinct")

    results = []
    for category in categories:
        accepted: list[CoverageEvidence] = []
        excluded: list[tuple[CoverageEvidence, str]] = []
        for item in evidence:
            if (item.organization_id, item.brokerage_account_id, item.category) != (
                organization_id, brokerage_account_id, category
            ):
                continue
            if item.interval.end <= requested.start or item.interval.start >= requested.end:
                continue
            _require_utc(item.reviewed_at)
            if item.reviewed_at > cutoff:
                continue
            if item.source_type != "synthetic":
                excluded.append((item, "unsupported_source"))
            elif item.batch_status != "complete":
                excluded.append((item, "batch_" + item.batch_status))
            elif item.interval.end > item.reviewed_at:
                excluded.append((item, "invalid_review_chronology"))
            else:
                accepted.append(item)

        accepted.sort(key=lambda item: (item.interval.start, item.interval.end, item.source_id))
        gaps = []
        cursor = requested.start
        for item in accepted:
            start = max(item.interval.start, requested.start)
            end = min(item.interval.end, requested.end)
            if start > cursor:
                gaps.append(Interval(cursor, start))
            cursor = max(cursor, end)
        if cursor < requested.end:
            gaps.append(Interval(cursor, requested.end))
        results.append(CategoryCoverage(category, tuple(gaps), tuple(accepted), tuple(excluded)))
    return tuple(results)
