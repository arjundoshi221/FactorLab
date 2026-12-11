"""The coverage list from the hub: watchlist add/remove and a listing's status (F-052).

Covered listings get statements, standardized fundamentals and (later) documents, Claude
summaries and models. Holdings join automatically from the broker snapshots; the
watchlist is what the user adds here. Which reasons count is
``configs/research/coverage.yaml``.

Writes are rejected cross-site (``same_origin``): Cloudflare Access is the hub's only
authentication.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from factorlab.clickhouse import ClickHouse
from factorlab.components.api.catalog_query import CatalogError
from factorlab.components.api.instruments import Instrument, InstrumentRepository
from factorlab.components.api.portfolio_tagging import same_origin
from factorlab.core.paths import config_dir
from factorlab.fundamentals import CoverageMember, CoveragePolicy

# Countries whose listings have a statements binding and a concept map (F-052, F-056).
FUNDAMENTALS_COUNTRIES = frozenset({"US", "IN"})


class WatchlistBody(BaseModel):
    note: str = Field(default="", max_length=500)


class Coverage(BaseModel):
    listing_id: UUID
    symbol: str
    covered: bool  # under the active policy
    reasons: list[str]  # 'holding' / 'watchlist' that apply now, policy or not
    policy: list[str]  # the active reasons (configs/research/coverage.yaml)
    watchlist: bool
    note: str = ""
    added_at: datetime | None = None
    updated_at: datetime | None = None
    fundamentals_supported: bool  # US (SEC filings) and India (NSE filings) listings


class WatchlistItem(BaseModel):
    listing_id: UUID
    entity_id: UUID | None
    symbol: str
    country: str
    reasons: list[str]


class Watchlist(BaseModel):
    policy: list[str]
    items: list[WatchlistItem]


class Store(Protocol):
    def watchlist_entry(self, listing_id: UUID) -> dict[str, Any] | None: ...
    def is_held(self, listing_id: UUID) -> bool: ...
    def set_watchlist(
        self,
        listing_id: UUID,
        *,
        entity_id: UUID | None,
        active: bool,
        note: str = "",
        added_by: str = "hub",
    ) -> dict[str, Any]: ...


class Members(Protocol):
    def members(self, policy: CoveragePolicy) -> list[CoverageMember]: ...


class Instruments(Protocol):
    def instrument(self, kind: Any, id: UUID) -> Instrument: ...


def load_policy() -> CoveragePolicy:
    path = config_dir() / "research" / "coverage.yaml"
    return CoveragePolicy.from_yaml(path.read_text(encoding="utf-8"))


class Service:
    def __init__(
        self,
        instruments: Instruments,
        store: Store,
        members: Members,
        policy: CoveragePolicy,
    ) -> None:
        self.instruments = instruments
        self.store = store
        self.members_reader = members
        self.policy = policy

    def status(self, listing_id: UUID) -> Coverage:
        item = self.instruments.instrument("listing", listing_id)
        entry = self.store.watchlist_entry(listing_id) or {}
        watched = bool(entry.get("active"))
        reasons = [
            r
            for r, on in (("holding", self.store.is_held(listing_id)), ("watchlist", watched))
            if on
        ]
        return Coverage(
            listing_id=listing_id,
            symbol=item.symbol,
            covered=any(r in self.policy.reasons for r in reasons),
            reasons=reasons,
            policy=list(self.policy.reasons),
            watchlist=watched,
            note=entry.get("note", ""),
            added_at=entry.get("added_at"),
            updated_at=entry.get("updated_at"),
            fundamentals_supported=item.country in FUNDAMENTALS_COUNTRIES,
        )

    def set(self, listing_id: UUID, *, active: bool, note: str = "") -> Coverage:
        item = self.instruments.instrument("listing", listing_id)
        self.store.set_watchlist(listing_id, entity_id=item.entity_id, active=active, note=note)
        return self.status(listing_id)

    def watchlist(self) -> Watchlist:
        everything = CoveragePolicy(("holding", "watchlist"))
        return Watchlist(
            policy=list(self.policy.reasons),
            items=[
                WatchlistItem(
                    listing_id=UUID(m.listing_id),
                    entity_id=UUID(m.entity_id) if m.entity_id else None,
                    symbol=m.symbol,
                    country=m.country_code,
                    reasons=list(m.reasons),
                )
                for m in self.members_reader.members(everything)
            ],
        )


def service() -> Service:
    from factorlab.storage.fundamentals_store import ClickHouseCoverageReader, CoverageStore

    client = ClickHouse.from_environment().client
    return Service(
        InstrumentRepository(client),
        CoverageStore(client),
        ClickHouseCoverageReader(client),
        load_policy(),
    )


Svc = Annotated[Service, Depends(service)]
router = APIRouter()


def _guard(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except CatalogError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@router.get("/coverage", response_model=Watchlist)
def coverage_list(svc: Svc) -> Watchlist:
    """Every listing covered by a holding or the watchlist, with its reasons."""
    return _guard(svc.watchlist)


@router.get("/coverage/listing/{listing_id}", response_model=Coverage)
def coverage_status(svc: Svc, listing_id: UUID) -> Coverage:
    return _guard(svc.status, listing_id)


@router.put("/watchlist/{listing_id}", response_model=Coverage)
def watch(
    svc: Svc, listing_id: UUID, request: Request, body: WatchlistBody | None = None
) -> Coverage:
    same_origin(request, "watchlist")
    return _guard(svc.set, listing_id, active=True, note=(body or WatchlistBody()).note)


@router.delete("/watchlist/{listing_id}", response_model=Coverage)
def unwatch(svc: Svc, listing_id: UUID, request: Request) -> Coverage:
    same_origin(request, "watchlist")
    return _guard(svc.set, listing_id, active=False)
