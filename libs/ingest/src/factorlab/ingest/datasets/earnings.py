"""``fundamentals.earnings_events`` and ``fundamentals.estimates`` contracts (F-053).

Both datasets are append-only snapshots: a record states what one source said about one
earnings event or estimate at ``observed_at``, the moment the value became known (a
filing's acceptance time, or the fetch time for a vendor snapshot). The sink writes a new
row only when the values differ from what that source last said, so a daily refetch of an
unchanged calendar writes nothing and the rows form a revision history.

Issuers are ``EntityRef``s (``alias_kind='cik'`` for US filers) with an optional ticker
hint, resolved by the DB service exactly as for ``fundamentals.filings``. Requests are the
same :class:`~factorlab.ingest.datasets.fundamentals.CompanyRequest` (CIK plus ticker), so
one coverage plan drives statements, earnings and estimates.

Vendor abstraction (ADR-0019): every source subclasses :class:`EarningsEventsSource` or
:class:`EstimatesSource`. A paid consensus vendor later (EODHD, FMP) is a new subclass and
a binding change; the tables, API and UI do not change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar, Literal, Protocol, runtime_checkable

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

EventStatus = Literal["scheduled", "reported"]
ReportTime = Literal["bmo", "amc", "dmh", "unknown"]  # before open, after close, during hours
EpsBasis = Literal["gaap", "adjusted", "unknown"]
EstimateKind = Literal[
    "consensus_mean",
    "consensus_median",
    "consensus_high",
    "consensus_low",
    "guidance_low",
    "guidance_mid",
    "guidance_high",
    "analyst",
    "count",
]
FISCAL_PERIODS = frozenset({"Q1", "Q2", "Q3", "Q4", "FY"})
RATING_BUCKETS = ("strong_buy", "buy", "hold", "sell", "strong_sell")


def fiscal_key(year: int, quarter: int) -> str:
    """The ``event_key`` of a vendor event that names its fiscal quarter."""
    return f"FY{year}Q{quarter}"


@dataclass(frozen=True, slots=True)
class EarningsEventRecord:
    """One source's view of one earnings release, as known at ``observed_at``.

    ``event_key`` is stable per source and event: :func:`fiscal_key` for vendors that name
    the fiscal quarter, the accession number for a regulator filing. Fields a record
    leaves ``None`` are unknown to that observation, not erased.
    """

    issuer: EntityRef
    event_key: str
    status: EventStatus
    observed_at: datetime
    report_date: date | None = None
    report_time: ReportTime = "unknown"
    fiscal_year: int | None = None
    fiscal_quarter: int | None = None
    period_end: date | None = None
    eps_actual: Decimal | None = None
    eps_estimate: Decimal | None = None
    revenue_actual: Decimal | None = None
    revenue_estimate: Decimal | None = None
    eps_basis: EpsBasis = "unknown"
    currency: str | None = None
    accession_number: str | None = None
    issuer_hint: InstrumentRef | None = None

    def __post_init__(self) -> None:
        if not self.event_key:
            raise ValueError("an earnings event needs an event_key")
        require_utc("observed_at", self.observed_at)
        for name in ("eps_actual", "eps_estimate", "revenue_actual", "revenue_estimate"):
            require_decimal(name, getattr(self, name))
        if self.fiscal_quarter is not None and not 1 <= self.fiscal_quarter <= 4:
            raise ValueError(f"fiscal_quarter must be 1..4, got {self.fiscal_quarter}")
        if self.currency is not None and len(self.currency) != 3:
            raise ValueError(f"currency must be ISO 4217, got {self.currency!r}")


@dataclass(frozen=True, slots=True)
class EstimateRecord:
    """One estimate, guidance figure, price target or recommendation count.

    ``fiscal_year`` / ``fiscal_period`` name the period estimated (``Q1``..``Q4``,
    ``FY``); both are ``None`` for undated figures such as price targets. ``bucket`` is
    the rating bucket of a ``count`` row (:data:`RATING_BUCKETS`), else empty.
    ``broker`` / ``analyst`` name the author of an ``analyst`` row.
    """

    issuer: EntityRef
    metric: str
    kind: EstimateKind
    value: Decimal
    observed_at: datetime
    fiscal_year: int | None = None
    fiscal_period: str | None = None
    period_end: date | None = None
    basis: EpsBasis = "unknown"
    bucket: str = ""
    currency: str | None = None
    analyst_count: int | None = None
    broker: str = ""
    analyst: str = ""
    issuer_hint: InstrumentRef | None = None

    def __post_init__(self) -> None:
        if not self.metric:
            raise ValueError("an estimate needs a metric")
        require_utc("observed_at", self.observed_at)
        require_decimal("value", self.value, optional=False)
        if self.fiscal_period is not None and self.fiscal_period not in FISCAL_PERIODS:
            raise ValueError(f"fiscal_period must be one of {sorted(FISCAL_PERIODS)}")
        if (self.fiscal_period is None) != (self.fiscal_year is None):
            raise ValueError("fiscal_year and fiscal_period go together")
        if self.kind == "count" and self.bucket not in RATING_BUCKETS:
            raise ValueError(f"a count needs a bucket in {RATING_BUCKETS}")
        if self.kind != "count" and self.bucket:
            raise ValueError("only count rows carry a bucket")
        if self.analyst_count is not None and self.analyst_count < 0:
            raise ValueError("analyst_count cannot be negative")
        if self.currency is not None and len(self.currency) != 3:
            raise ValueError(f"currency must be ISO 4217, got {self.currency!r}")


# Fields that describe what a source said (not who it is about or when it was seen).
EVENT_VALUES = (
    "status",
    "report_date",
    "report_time",
    "fiscal_year",
    "fiscal_quarter",
    "period_end",
    "eps_actual",
    "eps_estimate",
    "revenue_actual",
    "revenue_estimate",
    "eps_basis",
    "currency",
    "accession_number",
)
ESTIMATE_VALUES = ("value", "basis", "currency", "analyst_count")


def snapshot_key(row: EarningsEventRecord | EstimateRecord) -> tuple[object, ...]:
    """What one snapshot row is about, within its issuer and source."""
    if isinstance(row, EarningsEventRecord):
        return (row.event_key,)
    return (
        row.metric,
        row.kind,
        row.bucket,
        row.fiscal_year or 0,
        row.fiscal_period or "",
        row.period_end,
        row.broker,
        row.analyst,
    )


def snapshot_values(row: EarningsEventRecord | EstimateRecord) -> dict[str, object]:
    """The values a row states; ``None`` (and an ``unknown`` time or basis) states nothing."""
    names = EVENT_VALUES if isinstance(row, EarningsEventRecord) else ESTIMATE_VALUES
    found = {name: getattr(row, name) for name in names}
    return {k: v for k, v in found.items() if v is not None and v != "unknown"}


def says_nothing_new(
    state: dict[str, object] | None, row: EarningsEventRecord | EstimateRecord
) -> bool:
    """True when every value ``row`` states equals the source's merged last state.

    The merged state is, per value, the newest non-empty one the source stored for the
    key. Comparing against it (not the last row) lets a source whose feeds each know part
    of an event (a calendar row, a surprise row) refetch both daily without new rows.
    """
    if state is None:
        return False
    return all(_same(state.get(name), value) for name, value in snapshot_values(row).items())


def merged(
    state: dict[str, object] | None, row: EarningsEventRecord | EstimateRecord
) -> EarningsEventRecord | EstimateRecord:
    """``row`` completed with the source's last state: the full picture at ``observed_at``.

    Sinks store this, so every row is self-contained: two partial observations of one
    event at the same instant (same sort key) cannot erase each other's values, and a
    point-in-time read needs only the newest row.
    """
    if not state:
        return row
    return replace(row, **{**state, **snapshot_values(row)})  # type: ignore[arg-type]


def _same(stored: object, value: object) -> bool:
    # Stores keep four decimal places, so compare at that precision.
    if isinstance(stored, Decimal) and isinstance(value, Decimal):
        return stored.quantize(_TICK) == value.quantize(_TICK)
    return stored == value


_TICK = Decimal("0.0001")


class _CompanySource(ABC):
    provider: ClassVar[str]
    dataset: ClassVar[str]
    capabilities: ClassVar[Capabilities]
    instance: str

    @abstractmethod
    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        """Split a request into fetch units (pure)."""

    @abstractmethod
    def fetch(self, unit: FetchUnit) -> RawCapture:
        """Fetch one unit (impure: transport, auth, rate limits)."""


class EarningsEventsSource(_CompanySource):
    """Capability: report dates, report times, actuals and surprises.

    Implementations: ``FinnhubEarnings`` (calendar and surprises), ``EdgarEarningsReleases``
    (8-K Item 2.02 releases with exact acceptance times).
    """

    dataset: ClassVar[str] = "fundamentals.earnings_events"

    @abstractmethod
    def normalize(self, capture: RawCapture) -> Sequence[EarningsEventRecord]:
        """Captured bytes -> event records (pure, offline)."""


class EstimatesSource(_CompanySource):
    """Capability: consensus, per-analyst estimates, guidance, targets and ratings.

    Implementations: ``FinnhubEstimates`` (calendar consensus and recommendation trends on
    the free tier). Figures extracted from 8-K exhibits and research reports (F-054) arrive
    as the same records.
    """

    dataset: ClassVar[str] = "fundamentals.estimates"

    @abstractmethod
    def normalize(self, capture: RawCapture) -> Sequence[EstimateRecord]:
        """Captured bytes -> estimate records (pure, offline)."""


@runtime_checkable
class EarningsSink(ProviderStorage, Protocol):
    def write_earnings_events(
        self, rows: Sequence[EarningsEventRecord], *, provenance: Provenance
    ) -> WriteResult: ...


@runtime_checkable
class EstimatesSink(ProviderStorage, Protocol):
    def write_estimates(
        self, rows: Sequence[EstimateRecord], *, provenance: Provenance
    ) -> WriteResult: ...


__all__ = [
    "ESTIMATE_VALUES",
    "EVENT_VALUES",
    "FISCAL_PERIODS",
    "RATING_BUCKETS",
    "EarningsEventRecord",
    "EarningsEventsSource",
    "EarningsSink",
    "EpsBasis",
    "EstimateKind",
    "EstimateRecord",
    "EstimatesSink",
    "EstimatesSource",
    "EventStatus",
    "ReportTime",
    "fiscal_key",
    "merged",
    "says_nothing_new",
    "snapshot_key",
    "snapshot_values",
]
