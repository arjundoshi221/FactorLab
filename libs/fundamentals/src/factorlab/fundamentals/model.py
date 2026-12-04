"""Vendor-neutral fundamentals values: what mappers read and what they produce (F-052).

A :class:`ReportedFact` is one value as a filer reported it (any vendor, any taxonomy),
stamped with the moment it became public. A :class:`StandardizedFact` is a canonical
metric (``revenue``, ``eps_diluted``, ``cash``...) on a canonical basis, ready for models.
Neither carries a vendor identifier: entities and filings are opaque keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

# quarter: a single fiscal quarter; annual: a full fiscal year; ttm: the four quarters
# ending at period_end; instant: a balance at period_end.
Basis = Literal["quarter", "annual", "ttm", "instant"]
BASES: tuple[Basis, ...] = ("quarter", "annual", "ttm", "instant")


@dataclass(frozen=True, slots=True)
class ReportedFact:
    """One reported value. ``tag`` is ``<taxonomy>:<concept>`` (``us-gaap:Revenues``)."""

    entity: str
    filing: str  # opaque filing key (filing_id)
    accepted_at: datetime  # when the value became public (aware UTC)
    tag: str
    period_end: date
    value: Decimal
    unit: str  # vendor unit as reported: 'USD', 'USD/shares', 'shares', 'pure'
    period_start: date | None = None

    @property
    def taxonomy(self) -> str:
        return self.tag.split(":", 1)[0]

    @property
    def concept(self) -> str:
        return self.tag.split(":", 1)[-1]

    @property
    def days(self) -> int | None:
        return None if self.period_start is None else (self.period_end - self.period_start).days + 1


@dataclass(frozen=True, slots=True)
class StandardizedFact:
    """A canonical metric value, as known at ``as_of`` (the latest input's acceptance)."""

    entity: str
    metric: str
    basis: Basis
    period_end: date
    period_start: date | None
    value: Decimal
    unit: str  # 'currency' | 'per_share' | 'shares' | 'ratio'
    currency: str | None
    statement: str  # 'income' | 'balance' | 'cashflow'
    fiscal_year: int | None
    fiscal_quarter: int | None  # 1-4 for quarter basis; None for annual/ttm/instant
    method: str  # 'reported', 'ytd_difference', 'fy_minus_9m', 'sum_4q', 'formula', ...
    source_tags: tuple[str, ...]
    filing: str  # the input filing accepted last
    as_of: datetime

    @property
    def key(self) -> tuple[str, str, Basis, date | None, date]:
        """Identity of the value regardless of when it was known."""
        return (self.entity, self.metric, self.basis, self.period_start, self.period_end)


__all__ = ["BASES", "Basis", "ReportedFact", "StandardizedFact"]
