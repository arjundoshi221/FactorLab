"""Standardized fundamentals for one instrument, point in time (F-052).

``GET /hub/api/v1/market-data/instruments/{kind}/{id}/fundamentals`` returns the issuer's
income statement and cash flow on the requested basis (single quarters, fiscal years or
trailing twelve months) with the balance sheet at the same period ends, as known at
``as_of`` (default now): a restatement filed later never leaks into an earlier view.
A contract resolves to its underlying's issuer. Values come only through the
``FundamentalsReader`` port; nothing here knows which vendor reported them. The concept
map follows the listing's country (``MAPPERS``): US GAAP for US listings, Ind-AS for
Indian ones (F-056), each read at its own mapping version.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Annotated, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from factorlab.clickhouse import ClickHouse
from factorlab.components.api.catalog_query import CatalogError
from factorlab.components.api.instruments import Instrument, InstrumentRepository, Kind
from factorlab.fundamentals import (
    FundamentalsFrame,
    FundamentalsReader,
    IndAsMapper,
    StandardizedFact,
    UsGaapMapper,
    YamlConceptMapper,
)

FlowBasis = Literal["quarter", "annual", "ttm"]
# Listing country -> the concept map its issuer's statements are standardized with.
MAPPERS: dict[str, type[YamlConceptMapper]] = {"US": UsGaapMapper, "IN": IndAsMapper}
DEFAULT_MAPPER: type[YamlConceptMapper] = UsGaapMapper
STATEMENTS = ("income", "balance", "cashflow")
# Metrics drawn on the Ticker page's chart, in this order when present.
CHART_METRICS = ("revenue", "net_income", "eps_diluted", "fcf")
LABELS = {
    "eps_basic": "EPS (basic)",
    "eps_diluted": "EPS (diluted)",
    "fcf": "Free cash flow",
    "cfo": "Cash from operations",
    "cfi": "Cash from investing",
    "cff": "Cash from financing",
    "sbc": "Stock-based compensation",
    "d_and_a": "Depreciation & amortization",
    "ppe_net": "PP&E (net)",
    "sga": "SG&A",
    "r_and_d": "R&D",
    "capex": "Capital expenditure",
    "pretax_income_before_exceptional": "Pretax income before exceptional items",
    "share_of_associates_jv": "Share of associates & JVs",
    "net_income_incl_minority": "Net income incl. minority interest",
    "capital_work_in_progress": "Capital work in progress",
}


def label(metric: str) -> str:
    return LABELS.get(metric) or metric.replace("_", " ").capitalize()


class FundamentalRow(BaseModel):
    metric: str
    label: str
    unit: str  # 'currency' | 'per_share' | 'shares' | 'ratio'
    values: list[float | None]  # aligned with ``periods``
    methods: list[str | None]  # how each value was derived ('reported', 'ytd_difference', ...)


class StatementBlock(BaseModel):
    statement: str
    rows: list[FundamentalRow]


class FundamentalsResponse(BaseModel):
    kind: Kind
    id: UUID
    entity_id: UUID
    symbol: str
    name: str
    basis: FlowBasis
    as_of: datetime
    known_at: datetime | None  # the newest acceptance among the values shown
    mapping: str
    currency: str | None
    periods: list[date]
    labels: list[str]  # fiscal labels aligned with ``periods`` ('FY2025 Q3', 'FY2025', 'TTM')
    statements: list[StatementBlock]
    chart: list[str]  # metrics present among CHART_METRICS


class Instruments(Protocol):
    def instrument(self, kind: Kind, id: UUID) -> Instrument: ...


def mapper_for_country(country: str) -> YamlConceptMapper:
    return MAPPERS.get(country.strip().upper(), DEFAULT_MAPPER)()


class Service:
    """``readers`` maps a mapping version to its reader; ``reader`` serves any other."""

    def __init__(
        self,
        instruments: Instruments,
        reader: FundamentalsReader,
        *,
        readers: Mapping[str, FundamentalsReader] | None = None,
    ) -> None:
        self.instruments = instruments
        self.reader = reader
        self.readers = dict(readers or {})

    def _label(self, basis: FlowBasis, values: Iterable[StandardizedFact], end: date) -> str:
        flow = next((v for v in values if v.period_end == end and v.basis == basis), None)
        if basis == "ttm":
            return f"TTM {end.isoformat()}"
        if flow is None or flow.fiscal_year is None:
            return end.isoformat()
        if basis == "quarter" and flow.fiscal_quarter:
            return f"FY{flow.fiscal_year} Q{flow.fiscal_quarter}"
        return f"FY{flow.fiscal_year}"

    def fundamentals(
        self, kind: Kind, id: UUID, *, basis: FlowBasis, periods: int, as_of: datetime
    ) -> FundamentalsResponse:
        item = self.instruments.instrument(kind, id)
        mapper = mapper_for_country(item.country)
        reader = self.readers.get(mapper.version, self.reader)
        entity = str(item.entity_id)
        flows: FundamentalsFrame = reader.history(entity, basis=basis, as_of=as_of, periods=periods)
        ends = flows.periods()
        balances = reader.history(entity, basis="instant", as_of=as_of)
        values = [*flows.values, *(v for v in balances.values if v.period_end in ends)]
        by_key = {(v.metric, v.period_end): v for v in values}
        blocks: list[StatementBlock] = []
        for statement in STATEMENTS:
            rows: list[FundamentalRow] = []
            for metric, spec in mapper.metrics.items():  # statement and display order
                if spec.statement != statement:
                    continue
                cells = [by_key.get((metric, end)) for end in ends]
                if not any(cells):
                    continue
                rows.append(
                    FundamentalRow(
                        metric=metric,
                        label=label(metric),
                        unit=spec.unit,
                        values=[None if c is None else float(c.value) for c in cells],
                        methods=[None if c is None else c.method for c in cells],
                    )
                )
            if rows:
                blocks.append(StatementBlock(statement=statement, rows=rows))
        present = {row.metric for block in blocks for row in block.rows}
        currencies = [v.currency for v in values if v.currency]
        return FundamentalsResponse(
            kind=kind,
            id=id,
            entity_id=item.entity_id,
            symbol=item.symbol,
            name=item.name,
            basis=basis,
            as_of=as_of,
            known_at=max((v.as_of for v in values), default=None),
            mapping=mapper.version,
            currency=max(set(currencies), key=currencies.count) if currencies else None,
            periods=ends,
            labels=[self._label(basis, flows.values, end) for end in ends],
            statements=blocks,
            chart=[m for m in CHART_METRICS if m in present],
        )


def service() -> Service:
    from factorlab.storage.fundamentals_store import ClickHouseFundamentalsReader

    client = ClickHouse.from_environment().client
    readers = {
        m.version: ClickHouseFundamentalsReader(client, mapping=m.version)
        for m in {*MAPPERS.values(), DEFAULT_MAPPER}
    }
    return Service(InstrumentRepository(client), readers[DEFAULT_MAPPER.version], readers=readers)


router = APIRouter()


@router.get("/instruments/{kind}/{id}/fundamentals", response_model=FundamentalsResponse)
def fundamentals(
    svc: Annotated[Service, Depends(service)],
    kind: Kind,
    id: UUID,
    basis: FlowBasis = "quarter",
    periods: Annotated[int, Query(ge=1, le=40)] = 8,
    as_of: datetime | None = None,
) -> FundamentalsResponse:
    moment = (as_of or datetime.now(UTC)).astimezone(UTC)
    try:
        return svc.fundamentals(kind, id, basis=basis, periods=periods, as_of=moment)
    except CatalogError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
