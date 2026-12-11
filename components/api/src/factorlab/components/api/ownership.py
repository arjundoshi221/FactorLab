"""Shareholding pattern and corporate actions for one instrument, point in time (F-056).

``GET /hub/api/v1/market-data/instruments/{kind}/{id}/ownership`` returns the issuer's
quarterly shareholding pattern (promoter, public, employee trusts; newest quarter first)
and the security's corporate actions (dividends, splits including bonus issues, rights,
demergers; newest ex-date first), both as known at ``as_of`` (default now). A contract
resolves to its underlying. India listings have these today; anything else is an empty
view, not an error.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from factorlab.clickhouse import ClickHouse
from factorlab.components.api.catalog_query import CatalogError
from factorlab.components.api.instruments import Instrument, InstrumentRepository, Kind
from factorlab.storage.company_events_store import CorporateActionRow, ShareholdingRow

CATEGORIES = ("promoter", "public", "employee_trusts")


class ShareholdingPeriod(BaseModel):
    period_end: date
    observed_at: datetime  # the newest dissemination among the categories shown
    revised: bool
    percent: dict[str, float | None]  # category -> % of total shares


class CorporateAction(BaseModel):
    ex_date: date
    action_type: str  # 'dividend','split','rights','spinoff',...
    record_date: date | None
    split_from: int | None
    split_to: int | None
    cash_amount: float | None
    currency: str | None
    description: str


class OwnershipResponse(BaseModel):
    kind: Kind
    id: UUID
    entity_id: UUID
    symbol: str
    as_of: datetime
    categories: list[str]
    shareholding: list[ShareholdingPeriod]
    corporate_actions: list[CorporateAction]


class Instruments(Protocol):
    def instrument(self, kind: Kind, id: UUID) -> Instrument: ...


class Reader(Protocol):
    def shareholding(self, entity_id: UUID, *, as_of: datetime) -> Sequence[ShareholdingRow]: ...
    def corporate_actions(
        self, security_id: UUID, *, as_of: datetime
    ) -> Sequence[CorporateActionRow]: ...


class Service:
    def __init__(self, instruments: Instruments, reader: Reader) -> None:
        self.instruments = instruments
        self.reader = reader

    def ownership(
        self, kind: Kind, id: UUID, *, quarters: int, actions: int, as_of: datetime
    ) -> OwnershipResponse:
        item = self.instruments.instrument(kind, id)
        by_period: dict[date, list[ShareholdingRow]] = {}
        for row in self.reader.shareholding(item.entity_id, as_of=as_of):
            by_period.setdefault(row.period_end, []).append(row)
        periods = [
            ShareholdingPeriod(
                period_end=end,
                observed_at=max(r.observed_at for r in rows),
                revised=any(r.revised for r in rows),
                percent={r.category: None if r.percent is None else float(r.percent) for r in rows},
            )
            for end, rows in sorted(by_period.items(), reverse=True)[:quarters]
        ]
        present = {c for p in periods for c in p.percent}
        categories = [c for c in CATEGORIES if c in present]
        categories += sorted(present - set(CATEGORIES))
        return OwnershipResponse(
            kind=kind,
            id=id,
            entity_id=item.entity_id,
            symbol=item.symbol,
            as_of=as_of,
            categories=categories,
            shareholding=periods,
            corporate_actions=[
                CorporateAction(
                    ex_date=a.ex_date,
                    action_type=a.action_type,
                    record_date=a.record_date,
                    split_from=a.split_from,
                    split_to=a.split_to,
                    cash_amount=None if a.cash_amount is None else float(a.cash_amount),
                    currency=a.currency,
                    description=a.notes,
                )
                for a in self.reader.corporate_actions(item.security_id, as_of=as_of)[:actions]
            ],
        )


def service() -> Service:
    from factorlab.storage.company_events_store import ClickHouseCompanyEventsReader

    client = ClickHouse.from_environment().client
    return Service(InstrumentRepository(client), ClickHouseCompanyEventsReader(client))


router = APIRouter()


@router.get("/instruments/{kind}/{id}/ownership", response_model=OwnershipResponse)
def ownership(
    svc: Annotated[Service, Depends(service)],
    kind: Kind,
    id: UUID,
    quarters: Annotated[int, Query(ge=1, le=60)] = 12,
    actions: Annotated[int, Query(ge=1, le=200)] = 40,
    as_of: datetime | None = None,
) -> OwnershipResponse:
    moment = (as_of or datetime.now(UTC)).astimezone(UTC)
    try:
        return svc.ownership(kind, id, quarters=quarters, actions=actions, as_of=moment)
    except CatalogError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
