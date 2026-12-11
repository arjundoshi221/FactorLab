"""Point-in-time reads of earnings events and estimates (F-053).

Every stored row is a source's full picture of one key at ``observed_at`` (the sinks merge
partial observations before writing), so "as known at T" is the newest row per source and
key with ``observed_at <= T``. Volumes are per issuer and small, so rows are reduced here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

EVENT_COLUMNS = (
    "source",
    "event_key",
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
    "accession_number",
    "observed_at",
)
ESTIMATE_COLUMNS = (
    "source",
    "metric",
    "estimate_kind",
    "bucket",
    "basis",
    "fiscal_year",
    "fiscal_period",
    "period_end",
    "value",
    "analyst_count",
    "broker",
    "analyst",
    "observed_at",
)
EVENTS_SQL = (
    f"SELECT {', '.join(EVENT_COLUMNS)} FROM fundamentals.earnings_events FINAL "
    "WHERE entity_id = {entity:UUID} AND observed_at <= {as_of:DateTime64(3, 'UTC')} "
    "ORDER BY observed_at"
)
ESTIMATES_SQL = (
    f"SELECT {', '.join(ESTIMATE_COLUMNS)} FROM fundamentals.estimates FINAL "
    "WHERE entity_id = {entity:UUID} AND observed_at <= {as_of:DateTime64(3, 'UTC')} "
    "ORDER BY observed_at"
)
# Fiscal labels of the issuer's statement periods (to place an 8-K release in a quarter).
PERIODS_SQL = (
    "SELECT period_end, fiscal_year, fiscal_period FROM fundamentals.filings FINAL "
    "WHERE entity_id = {entity:UUID} AND period_end IS NOT NULL AND fiscal_year IS NOT NULL "
    "AND fiscal_period IN ('Q1', 'Q2', 'Q3', 'FY') "
    "AND form_type IN ('10-Q', '10-K', '10-Q/A', '10-K/A', '20-F', '40-F')"
)


@dataclass(frozen=True, slots=True)
class StoredEvent:
    source: str
    event_key: str
    status: str
    report_date: date | None
    report_time: str
    fiscal_year: int | None
    fiscal_quarter: int | None
    period_end: date | None
    eps_actual: Decimal | None
    eps_estimate: Decimal | None
    revenue_actual: Decimal | None
    revenue_estimate: Decimal | None
    eps_basis: str
    accession_number: str | None
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class StoredEstimate:
    source: str
    metric: str
    kind: str
    bucket: str
    basis: str
    fiscal_year: int | None
    fiscal_period: str | None
    period_end: date | None
    value: Decimal
    analyst_count: int | None
    broker: str
    analyst: str
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class FiscalPeriod:
    period_end: date
    fiscal_year: int
    fiscal_quarter: int  # FY -> 4


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class ClickHouseEarningsReader:
    def __init__(self, client: Any) -> None:
        self.client = client

    def _rows(self, sql: str, entity: UUID, as_of: datetime) -> list[tuple[Any, ...]]:
        return self.client.query(sql, parameters={"entity": entity, "as_of": as_of}).result_rows

    def events(self, entity: UUID, *, as_of: datetime) -> list[StoredEvent]:
        latest: dict[tuple[str, str], StoredEvent] = {}
        for row in self._rows(EVENTS_SQL, entity, as_of):
            values = dict(zip(EVENT_COLUMNS, row, strict=True))
            values["observed_at"] = _utc(values["observed_at"])
            event = StoredEvent(**values)
            latest[(event.source, event.event_key)] = event
        return list(latest.values())

    def estimates(self, entity: UUID, *, as_of: datetime) -> list[StoredEstimate]:
        latest: dict[tuple[Any, ...], StoredEstimate] = {}
        for row in self._rows(ESTIMATES_SQL, entity, as_of):
            v = dict(zip(ESTIMATE_COLUMNS, row, strict=True))
            item = StoredEstimate(
                source=v["source"],
                metric=v["metric"],
                kind=v["estimate_kind"],
                bucket=v["bucket"],
                basis=v["basis"],
                fiscal_year=v["fiscal_year"] or None,
                fiscal_period=v["fiscal_period"] or None,
                period_end=v["period_end"],
                value=Decimal(v["value"]),
                analyst_count=v["analyst_count"],
                broker=v["broker"],
                analyst=v["analyst"],
                observed_at=_utc(v["observed_at"]),
            )
            key = (
                item.source,
                item.metric,
                item.kind,
                item.bucket,
                item.fiscal_year,
                item.fiscal_period,
                item.period_end,
                item.broker,
                item.analyst,
            )
            latest[key] = item
        return list(latest.values())

    def fiscal_periods(self, entity: UUID) -> list[FiscalPeriod]:
        rows = self.client.query(PERIODS_SQL, parameters={"entity": entity}).result_rows
        found = {
            end: FiscalPeriod(end, int(fy), 4 if fp == "FY" else int(str(fp)[1]))
            for end, fy, fp in rows
        }
        return sorted(found.values(), key=lambda p: p.period_end)


__all__ = [
    "ClickHouseEarningsReader",
    "FiscalPeriod",
    "StoredEstimate",
    "StoredEvent",
]
