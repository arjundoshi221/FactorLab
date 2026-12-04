"""``fundamentals.filings`` dataset contract: regulatory filings + XBRL line items (07 §5.5, P8).

Records name the issuer by an ``EntityRef`` (``alias_kind='cik'`` for SEC) and may
carry a ticker hint; the DB service resolves the issuer entity and mints
``filing_id`` from the accession number (rule R5). Values are reported, not
standardised: ``tag`` is the filer's XBRL concept and ``unit`` the XBRL unit.

Vendor abstraction (ADR-0019, F-052): every source of this dataset subclasses
:class:`FinancialStatementsSource`, and the ticker -> regulator-id lookup that feeds its
requests is an :class:`IssuerIdentifierSource`. Downstream code (standardizer, models,
API) depends on these classes and the records, never on a provider package, so a
vendor swap is a new subclass plus a binding change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar, Literal, Protocol, runtime_checkable

from factorlab.ingest.datasets.common import (
    Capabilities,
    EntityRef,
    FetchUnit,
    InstrumentRef,
    WriteResult,
    require_decimal,
    require_utc,
)
from factorlab.ingest.provider import Provenance, ProviderStorage, RawCapture

PeriodType = Literal["annual", "quarterly", "other"]


@dataclass(frozen=True, slots=True)
class CompanyRef:
    """Which filer to fetch: regulator id plus an optional ticker for issuer resolution."""

    cik: str
    ticker: str | None = None
    country_code: str = "US"

    def __post_init__(self) -> None:
        if not self.cik.isdigit() or len(self.cik) > 10:
            raise ValueError(f"CIK must be up to 10 digits, got {self.cik!r}")

    @property
    def padded(self) -> str:
        return self.cik.zfill(10)


@dataclass(frozen=True, slots=True)
class CompanyRequest:
    market: str
    companies: tuple[CompanyRef, ...]
    params: Mapping[str, Any] = field(default_factory=dict, hash=False)


@dataclass(frozen=True, slots=True)
class FundamentalFilingRecord:
    """One filing header. Feeds may know different parts of it.

    ``accepted_at`` is the regulator's acceptance time, the moment the filing became
    public; ``None`` when this feed does not know it (SEC companyfacts). Fields a feed
    leaves ``None`` never erase what another feed already stored for the same filing.
    """

    issuer: EntityRef
    accession_number: str
    form_type: str
    filing_date: date
    filing_url: str
    period_end: date | None = None
    period_type: PeriodType = "other"
    fiscal_year: int | None = None
    fiscal_period: str | None = None
    is_amendment: bool = False
    issuer_hint: InstrumentRef | None = None
    accepted_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.accession_number:
            raise ValueError("a filing needs an accession number")
        if self.accepted_at is not None:
            require_utc("accepted_at", self.accepted_at)


@dataclass(frozen=True, slots=True)
class LineItemRecord:
    issuer: EntityRef
    accession_number: str
    taxonomy: str
    tag: str
    period_end: date
    value: Decimal
    unit: str
    period_start: date | None = None
    frame: str | None = None
    issuer_hint: InstrumentRef | None = None

    def __post_init__(self) -> None:
        require_decimal("value", self.value, optional=False)
        if self.period_start is not None and self.period_start > self.period_end:
            raise ValueError(f"{self.tag}: period_start after period_end")


FundamentalsRow = FundamentalFilingRecord | LineItemRecord


class FinancialStatementsSource(ABC):
    """Capability: as-reported filings and their line items (``fundamentals.filings``).

    Implementations: ``EdgarCompanyFacts`` (SEC EDGAR). A later EODHD or FMP statements
    feed is another subclass; its line items use its own ``taxonomies`` and a matching
    ``ConceptMapper`` turns them into canonical metrics.
    """

    provider: ClassVar[str]
    dataset: ClassVar[str] = "fundamentals.filings"
    capabilities: ClassVar[Capabilities]
    taxonomies: ClassVar[frozenset[str]]  # every LineItemRecord.taxonomy it may emit
    instance: str

    @abstractmethod
    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        """Split a request into fetch units (pure)."""

    @abstractmethod
    def fetch(self, unit: FetchUnit) -> RawCapture:
        """Fetch one unit (impure: transport, auth, rate limits)."""

    @abstractmethod
    def normalize(self, capture: RawCapture) -> Sequence[FundamentalsRow]:
        """Captured bytes -> filing and line-item records (pure, offline)."""

    @abstractmethod
    def changed_since(self, companies: Sequence[CompanyRef], since: datetime) -> frozenset[str]:
        """The padded regulator ids among ``companies`` with a filing accepted after ``since``.

        Lets a daily run refetch only filers with something new. Impure; may over-report
        (a false positive costs one refetch) but must not miss a filing.
        """


class IssuerIdentifierSource(ABC):
    """Capability: map exchange tickers to regulator filer ids (SEC CIK).

    Implementations: ``EdgarTickerMap``. Feeds the planner, which turns coverage
    tickers into a :class:`CompanyRequest`; the fundamentals sink records the learned
    ``cik`` alias on the issuer entity when it first writes for it.
    """

    provider: ClassVar[str]

    @abstractmethod
    def lookup(
        self, symbols: Sequence[str], *, country_code: str = "US"
    ) -> Mapping[str, CompanyRef]:
        """Ticker (upper case) -> :class:`CompanyRef`; unknown tickers are left out."""


@runtime_checkable
class FundamentalsSink(ProviderStorage, Protocol):
    def write_fundamentals(
        self, rows: Sequence[FundamentalsRow], *, provenance: Provenance
    ) -> WriteResult: ...


__all__ = [
    "CompanyRef",
    "CompanyRequest",
    "FinancialStatementsSource",
    "FundamentalFilingRecord",
    "FundamentalsRow",
    "FundamentalsSink",
    "IssuerIdentifierSource",
    "LineItemRecord",
    "PeriodType",
]
