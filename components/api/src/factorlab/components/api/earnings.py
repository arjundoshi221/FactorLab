"""Earnings and estimates for one instrument, point in time (F-053).

``GET /hub/api/v1/market-data/instruments/{kind}/{id}/earnings`` returns the issuer's next
scheduled report, its recent reported quarters with EPS and revenue against consensus,
upcoming consensus by fiscal quarter and analyst recommendation counts, as known at
``as_of`` (default now).

Events from several sources are merged into one row per release:

* vendor events (``event_key`` = ``FY<y>Q<q>``) are combined by fiscal quarter, the
  higher-priority source's value winning field by field;
* an SEC 8-K earnings release (``event_key`` = accession number) carries the exact
  acceptance time. It joins the vendor event reported within three days of it, else the
  vendor event whose fiscal period it follows, else the quarter its issuer's statements
  place it in; otherwise it stands alone as a dated release. Its date and session win
  over a vendor's, being the regulator's record.

Nothing here knows a vendor: when several vendors report the same field the first source
in ``SOURCE_ORDER`` wins, then sources in name order.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from factorlab.clickhouse import ClickHouse
from factorlab.components.api.catalog_query import CatalogError
from factorlab.components.api.instruments import Instrument, InstrumentRepository, Kind
from factorlab.storage.earnings_store import FiscalPeriod, StoredEstimate, StoredEvent

# Vendor priority for the same field; unlisted sources follow in name order.
SOURCE_ORDER: tuple[str, ...] = ()
SAME_RELEASE = timedelta(days=3)
RELEASE_LAG = timedelta(days=100)  # a quarter's release follows its period end within this
RATINGS = ("strong_buy", "buy", "hold", "sell", "strong_sell")


class EarningsEvent(BaseModel):
    label: str | None  # 'FY2026 Q4'
    fiscal_year: int | None
    fiscal_quarter: int | None
    period_end: date | None
    report_date: date | None
    report_time: str  # 'bmo' | 'amc' | 'dmh' | 'unknown'
    status: str  # 'scheduled' | 'reported'
    eps_actual: float | None
    eps_estimate: float | None
    eps_surprise_pct: float | None
    revenue_actual: float | None
    revenue_estimate: float | None
    revenue_surprise_pct: float | None
    eps_basis: str
    accession_number: str | None
    filing_url: str | None
    sources: list[str]


class Consensus(BaseModel):
    label: str
    fiscal_year: int
    fiscal_period: str
    metric: str  # 'eps' | 'revenue'
    value: float
    basis: str
    source: str
    observed_at: datetime


class Recommendation(BaseModel):
    period: date
    strong_buy: int
    buy: int
    hold: int
    sell: int
    strong_sell: int
    source: str


class EarningsResponse(BaseModel):
    kind: Kind
    id: UUID
    entity_id: UUID
    symbol: str
    name: str
    as_of: datetime
    known_at: datetime | None
    next: EarningsEvent | None
    history: list[EarningsEvent]  # reported, newest first
    consensus: list[Consensus]  # periods not yet reported
    recommendations: list[Recommendation]  # newest month first
    sources: list[str]


class Reader(Protocol):
    def events(self, entity: UUID, *, as_of: datetime) -> list[StoredEvent]: ...
    def estimates(self, entity: UUID, *, as_of: datetime) -> list[StoredEstimate]: ...
    def fiscal_periods(self, entity: UUID) -> list[FiscalPeriod]: ...


class Instruments(Protocol):
    def instrument(self, kind: Kind, id: UUID) -> Instrument: ...


def _rank(source: str) -> tuple[int, str]:
    order = SOURCE_ORDER.index(source) if source in SOURCE_ORDER else len(SOURCE_ORDER)
    return (order, source)


@dataclass
class Merged:
    fiscal: tuple[int, int] | None
    period_end: date | None = None
    report_date: date | None = None
    report_time: str = "unknown"
    status: str = "scheduled"
    eps_actual: Decimal | None = None
    eps_estimate: Decimal | None = None
    revenue_actual: Decimal | None = None
    revenue_estimate: Decimal | None = None
    eps_basis: str = "unknown"
    accession_number: str | None = None
    filed: bool = False  # a regulator release fixed the date and session
    sources: list[str] = field(default_factory=list)
    observed: datetime | None = None

    def absorb(self, event: StoredEvent) -> None:
        for name in (
            "period_end",
            "report_date",
            "eps_actual",
            "eps_estimate",
            "revenue_actual",
            "revenue_estimate",
            "accession_number",
        ):
            if getattr(self, name) is None:
                setattr(self, name, getattr(event, name))
        if self.report_time == "unknown":
            self.report_time = event.report_time
        if self.eps_basis == "unknown":
            self.eps_basis = event.eps_basis
        if event.status == "reported":
            self.status = "reported"
        self.sources.append(event.source)
        self.observed = max(filter(None, (self.observed, event.observed_at)))

    def release(self, event: StoredEvent) -> None:
        """An exact regulator release: its date and session win."""
        self.report_date = event.report_date
        self.report_time = event.report_time
        self.accession_number = event.accession_number
        self.status = "reported"
        self.filed = True
        self.sources.append(event.source)
        self.observed = max(filter(None, (self.observed, event.observed_at)))


def _quarter_of(day: date, periods: Sequence[FiscalPeriod]) -> FiscalPeriod | None:
    """The statement period a release on ``day`` reports: the last one ending before it."""
    before = [p for p in periods if p.period_end < day and day - p.period_end <= RELEASE_LAG]
    return before[-1] if before else None


def merge_events(events: Sequence[StoredEvent], periods: Sequence[FiscalPeriod]) -> list[Merged]:
    vendor = [e for e in events if e.fiscal_year and e.fiscal_quarter]
    filed = sorted(
        (e for e in events if not (e.fiscal_year and e.fiscal_quarter) and e.report_date),
        key=lambda e: e.report_date or date.min,
    )
    merged: dict[tuple[int, int], Merged] = {}
    for event in sorted(vendor, key=lambda e: _rank(e.source)):
        key = (int(event.fiscal_year or 0), int(event.fiscal_quarter or 0))
        merged.setdefault(key, Merged(key)).absorb(event)
    by_end = {p.period_end: p for p in periods}
    for row in merged.values():  # a vendor period end the statements also know
        if row.period_end is None and row.fiscal:
            row.period_end = next(
                (p.period_end for p in periods if (p.fiscal_year, p.fiscal_quarter) == row.fiscal),
                None,
            )
    alone: list[Merged] = []
    for release in filed:
        day = release.report_date
        assert day is not None
        target = next(
            (
                m
                for m in merged.values()
                if not m.filed and m.report_date and abs(m.report_date - day) <= SAME_RELEASE
            ),
            None,
        ) or next(
            (
                m
                for m in merged.values()
                if not m.filed
                and m.period_end
                and m.period_end < day
                and day - m.period_end <= RELEASE_LAG
            ),
            None,
        )
        if target is None:
            period = _quarter_of(day, periods)
            if period is not None:
                key = (period.fiscal_year, period.fiscal_quarter)
                target = merged.get(key)
                if target is None or target.filed:
                    target = merged[key] = Merged(key, period_end=period.period_end)
        if target is None:
            target = Merged(None)
            alone.append(target)
        target.release(release)
        if target.period_end and target.period_end in by_end and target.fiscal is None:
            p = by_end[target.period_end]
            target.fiscal = (p.fiscal_year, p.fiscal_quarter)
    return [*merged.values(), *alone]


def _pct(actual: Decimal | None, estimate: Decimal | None) -> float | None:
    if actual is None or estimate is None or estimate == 0:
        return None
    return round(float((actual - estimate) / abs(estimate) * 100), 2)


def _num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _filing_url(accession: str | None) -> str | None:
    if not accession or accession.count("-") != 2:
        return None
    cik = int(accession.split("-")[0])
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"


def to_event(row: Merged) -> EarningsEvent:
    year, quarter = row.fiscal or (None, None)
    return EarningsEvent(
        label=f"FY{year} Q{quarter}" if row.fiscal else None,
        fiscal_year=year,
        fiscal_quarter=quarter,
        period_end=row.period_end,
        report_date=row.report_date,
        report_time=row.report_time,
        status=row.status,
        eps_actual=_num(row.eps_actual),
        eps_estimate=_num(row.eps_estimate),
        eps_surprise_pct=_pct(row.eps_actual, row.eps_estimate),
        revenue_actual=_num(row.revenue_actual),
        revenue_estimate=_num(row.revenue_estimate),
        revenue_surprise_pct=_pct(row.revenue_actual, row.revenue_estimate),
        eps_basis=row.eps_basis,
        accession_number=row.accession_number,
        filing_url=_filing_url(row.accession_number),
        sources=sorted(set(row.sources), key=_rank),
    )


class Service:
    def __init__(self, instruments: Instruments, reader: Reader) -> None:
        self.instruments = instruments
        self.reader = reader

    def earnings(self, kind: Kind, id: UUID, *, as_of: datetime, history: int) -> EarningsResponse:
        item = self.instruments.instrument(kind, id)
        entity = item.entity_id
        events = self.reader.events(entity, as_of=as_of)
        estimates = self.reader.estimates(entity, as_of=as_of)
        rows = merge_events(events, self.reader.fiscal_periods(entity))
        today = as_of.astimezone(UTC).date()
        upcoming = sorted(
            (
                r
                for r in rows
                if r.status == "scheduled" and r.report_date and r.report_date >= today
            ),
            key=lambda r: r.report_date or date.max,
        )
        reported = sorted(
            (r for r in rows if r.status == "reported"),
            key=lambda r: r.report_date or r.period_end or date.min,
            reverse=True,
        )
        done = {r.fiscal for r in reported if r.fiscal}
        consensus = sorted(
            (
                Consensus(
                    label=f"FY{e.fiscal_year} {e.fiscal_period}",
                    fiscal_year=e.fiscal_year,
                    fiscal_period=e.fiscal_period,
                    metric=e.metric,
                    value=float(e.value),
                    basis=e.basis,
                    source=e.source,
                    observed_at=e.observed_at,
                )
                for e in estimates
                if e.metric in ("eps", "revenue")
                and e.kind == "consensus_mean"
                and e.fiscal_year
                and e.fiscal_period
                and not (
                    e.fiscal_period.startswith("Q")
                    and (e.fiscal_year, int(e.fiscal_period[1])) in done
                )
            ),
            key=lambda c: (c.fiscal_year, c.fiscal_period, c.metric, _rank(c.source)),
        )
        months: dict[tuple[date, str], dict[str, int]] = {}
        for e in estimates:
            if e.metric == "recommendation" and e.kind == "count" and e.period_end:
                months.setdefault((e.period_end, e.source), {})[e.bucket] = int(e.value)
        recommendations = [
            Recommendation(period=period, source=source, **{b: counts.get(b, 0) for b in RATINGS})
            for (period, source), counts in sorted(months.items(), reverse=True)
        ][:6]
        seen = [*(e.observed_at for e in events), *(e.observed_at for e in estimates)]
        return EarningsResponse(
            kind=kind,
            id=id,
            entity_id=entity,
            symbol=item.symbol,
            name=item.name,
            as_of=as_of,
            known_at=max(seen, default=None),
            next=to_event(upcoming[0]) if upcoming else None,
            history=[to_event(r) for r in reported[:history]],
            consensus=consensus,
            recommendations=recommendations,
            sources=sorted({e.source for e in events} | {e.source for e in estimates}, key=_rank),
        )


def service() -> Service:
    from factorlab.storage.earnings_store import ClickHouseEarningsReader

    client = ClickHouse.from_environment().client
    return Service(InstrumentRepository(client), ClickHouseEarningsReader(client))


router = APIRouter()


@router.get("/instruments/{kind}/{id}/earnings", response_model=EarningsResponse)
def earnings(
    svc: Annotated[Service, Depends(service)],
    kind: Kind,
    id: UUID,
    history: Annotated[int, Query(ge=1, le=40)] = 8,
    as_of: datetime | None = None,
) -> EarningsResponse:
    moment = (as_of or datetime.now(UTC)).astimezone(UTC)
    try:
        return svc.earnings(kind, id, as_of=moment, history=history)
    except CatalogError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


__all__ = ["Service", "merge_events", "router", "service"]
