"""``fundamentals.shareholding`` contract: who owns a listed company (F-056).

Indian companies file their shareholding pattern with the exchange every quarter (SEBI
LODR Reg 31): the promoter group's and the public's share of the equity, and since 2023
the employee benefit trusts'. A record is one category's holding at one period end, as
the exchange disseminated it at ``observed_at``. A revised filing for the same period is a
new observation, never an overwrite, so point-in-time reads take per category the newest
row with ``observed_at <= as_of``.

Issuers are ``EntityRef``s (``alias_kind='isin'`` for India) resolved by the DB service as
for ``fundamentals.filings``; requests are the same ``CompanyRequest``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar, Protocol, runtime_checkable

from factorlab.ingest.datasets.common import (
    Capabilities,
    EntityRef,
    FetchUnit,
    InstrumentRef,
    WriteResult,
    require_decimal,
    require_utc,
)
from factorlab.ingest.datasets.fundamentals import CompanyRequest
from factorlab.ingest.provider import Provenance, ProviderStorage, RawCapture

# 'promoter' (promoter and promoter group), 'public', 'employee_trusts'; a vendor with the
# full pattern adds finer categories ('fii', 'dii', 'mutual_funds', ...) without a change.
SHAREHOLDING_CATEGORIES = frozenset({"promoter", "public", "employee_trusts"})


@dataclass(frozen=True, slots=True)
class ShareholdingRecord:
    """One category's share of the equity at ``period_end``, known at ``observed_at``."""

    issuer: EntityRef
    period_end: date
    category: str
    observed_at: datetime
    percent: Decimal | None = None  # of total shares, 0..100
    shares: Decimal | None = None
    holders: int | None = None
    pledged_percent: Decimal | None = None  # of the category's own shares
    filing_key: str = ""  # the source's id for the filing (revisions differ)
    revised: bool = False
    issuer_hint: InstrumentRef | None = None

    def __post_init__(self) -> None:
        if not self.category or self.category != self.category.strip().lower():
            raise ValueError(f"category must be lowercase and non-empty, got {self.category!r}")
        require_utc("observed_at", self.observed_at)
        for name in ("percent", "shares", "pledged_percent"):
            require_decimal(name, getattr(self, name))
        for name in ("percent", "pledged_percent"):
            value = getattr(self, name)
            if value is not None and not Decimal(0) <= value <= Decimal(100):
                raise ValueError(f"{name} must be 0..100, got {value}")


class ShareholdingSource(ABC):
    """Capability: periodic shareholding patterns. Implementation: ``NseShareholding``."""

    provider: ClassVar[str]
    dataset: ClassVar[str] = "fundamentals.shareholding"
    capabilities: ClassVar[Capabilities]
    instance: str

    @abstractmethod
    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        """Split a request into fetch units (pure)."""

    @abstractmethod
    def fetch(self, unit: FetchUnit) -> RawCapture:
        """Fetch one unit (impure: transport, auth, rate limits)."""

    @abstractmethod
    def normalize(self, capture: RawCapture) -> Sequence[ShareholdingRecord]:
        """Captured bytes -> shareholding records (pure, offline)."""


@runtime_checkable
class ShareholdingSink(ProviderStorage, Protocol):
    def write_shareholding(
        self, rows: Sequence[ShareholdingRecord], *, provenance: Provenance
    ) -> WriteResult: ...


__all__ = [
    "SHAREHOLDING_CATEGORIES",
    "ShareholdingRecord",
    "ShareholdingSink",
    "ShareholdingSource",
]
