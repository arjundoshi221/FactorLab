"""FactorLab FastAPI application."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path as FileSystemPath
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from factorlab.clickhouse import ClickHouse
from factorlab.components.api.auth import require_api_key
from factorlab.components.api.catalog import (
    CatalogIndex,
    CatalogService,
    CatalogTableDetail,
    PipelineRunsPage,
    PipelinesResponse,
    RowsPage,
    TableActivity,
    TableStats,
)
from factorlab.components.api.catalog_query import (
    CatalogError,
    RowsRequest,
    parse_filters,
    parse_timestamp,
)
from factorlab.components.api.collection_plan import CACHE as COLLECTION_PLAN_CACHE
from factorlab.components.api.collection_plan import CollectionPlan, build_collection_plan
from factorlab.components.api.coverage import router as coverage_router
from factorlab.components.api.docker_images import DockerImagesResponse, read_docker_images_snapshot
from factorlab.components.api.earnings import router as earnings_router
from factorlab.components.api.flex_sync import router as flex_sync_router
from factorlab.components.api.fundamentals import router as fundamentals_router
from factorlab.components.api.futures import router as futures_router
from factorlab.components.api.hub import HubOverview, HubOverviewService, HubRepository
from factorlab.components.api.indexes import router as indexes_router
from factorlab.components.api.india import (
    IndiaCandlesPage,
    IndiaCandlesRepository,
    IndiaDailyStatsPage,
    IndiaInstrumentsPage,
    IndiaMarketStats,
)
from factorlab.components.api.india_hub import (
    IndiaHubInstrument,
    IndiaHubInstrumentDays,
    IndiaHubInstrumentPage,
    IndiaHubRepository,
    default_india_history_range,
)
from factorlab.components.api.india_observability import (
    IndiaAnomaliesPage,
    IndiaCollectionActivity,
    IndiaCoveragePage,
    IndiaDashboard,
    IndiaFreshnessPage,
    IndiaGapsPage,
    IndiaIngestionRun,
    IndiaIngestionRunsPage,
    IndiaInstrumentSummary,
    IndiaMetricsSeries,
    IndiaObservabilityRepository,
    IndiaSourceStatusPage,
)
from factorlab.components.api.instrument_matrix import router as instrument_matrix_router
from factorlab.components.api.instruments import router as instruments_router
from factorlab.components.api.market_data import router as market_data_router
from factorlab.components.api.monitoring import repository as monitoring_repository
from factorlab.components.api.monitoring import router as monitoring_router
from factorlab.components.api.monitoring_summary import CACHE as SUMMARY_CACHE
from factorlab.components.api.monitoring_summary import Summary, build_summary
from factorlab.components.api.ownership import router as ownership_router
from factorlab.components.api.political import PoliticalTradesPage, PoliticalTradesRepository
from factorlab.components.api.political_observability import (
    PoliticalAnomaliesPage,
    PoliticalCollectionActivity,
    PoliticalCoveragePage,
    PoliticalDashboard,
    PoliticalFreshnessPage,
    PoliticalLegislatorsPage,
    PoliticalLegislatorSummary,
    PoliticalMetricsSeries,
    PoliticalObservabilityRepository,
    PoliticalSourceStatusPage,
    PoliticalTickersPage,
    PoliticalTickerSummary,
)
from factorlab.components.api.portfolio import router as portfolio_router
from factorlab.components.api.portfolio_ledger import router as portfolio_ledger_router
from factorlab.components.api.portfolio_performance import router as portfolio_performance_router
from factorlab.components.api.portfolio_tagging import router as portfolio_tagging_router
from factorlab.components.api.portfolio_trades import router as portfolio_trades_router
from factorlab.components.api.schema_map import (
    SchemaMapRepository,
    SchemaMapResponse,
    SchemaMapService,
)
from factorlab.components.api.us import router as us_router
from factorlab.core import paths
from factorlab.core.logging import log_context
from factorlab.runtime.monitor import monitor_client


@asynccontextmanager
async def lifespan(app):
    client = monitor_client("api")
    client.heartbeat("starting")

    async def heartbeat():
        while True:
            client.heartbeat()
            await asyncio.sleep(client.interval_s)

    task = asyncio.create_task(heartbeat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        client.heartbeat("stopping")


app = FastAPI(
    lifespan=lifespan,
    title="FactorLab API",
    version="0.1.0",
    description="Private read API for FactorLab research data.",
)

_access_log = logging.getLogger("factorlab.api.access")
# Probes poll these; log them at DEBUG so INFO shows real traffic.
_QUIET_PATHS = frozenset({"/health"})


@app.middleware("http")
async def _log_requests(request: Request, call_next):  # type: ignore[no-untyped-def]
    """One structured line per request; ``request_id`` is Cloudflare's ray id."""
    started = time.perf_counter()
    ray = request.headers.get("cf-ray")
    status = 500
    with log_context(request_id=ray):
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", request.url.path)
            level = logging.DEBUG if route in _QUIET_PATHS and status < 400 else logging.INFO
            _access_log.log(
                level,
                "%s %s %d",
                request.method,
                route,
                status,
                extra={
                    "method": request.method,
                    "route": route,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )


app.include_router(
    us_router, prefix="/api/v1/us", tags=["us"], dependencies=[Depends(require_api_key)]
)
app.include_router(us_router, prefix="/hub/api/v1/us", tags=["hub-us"])
app.include_router(indexes_router, prefix="/hub/api/v1/us", tags=["hub-us"])
app.include_router(futures_router, prefix="/hub/api/v1/us", tags=["hub-us"])
app.include_router(instruments_router, prefix="/hub/api/v1/market-data", tags=["hub-market-data"])
app.include_router(fundamentals_router, prefix="/hub/api/v1/market-data", tags=["hub-market-data"])
app.include_router(earnings_router, prefix="/hub/api/v1/market-data", tags=["hub-market-data"])
app.include_router(ownership_router, prefix="/hub/api/v1/market-data", tags=["hub-market-data"])
app.include_router(coverage_router, prefix="/hub/api/v1/market-data", tags=["hub-market-data"])
app.include_router(
    instrument_matrix_router, prefix="/hub/api/v1/market-data", tags=["hub-market-data"]
)
app.include_router(market_data_router, prefix="/hub/api/v1/market-data", tags=["hub-market-data"])
app.include_router(monitoring_router, prefix="/hub/api/v1/monitoring", tags=["hub-monitoring"])
app.include_router(portfolio_router, prefix="/hub/api/v1/portfolio", tags=["hub-portfolio"])
app.include_router(portfolio_tagging_router, prefix="/hub/api/v1/portfolio", tags=["hub-portfolio"])
app.include_router(portfolio_ledger_router, prefix="/hub/api/v1/portfolio", tags=["hub-portfolio"])
app.include_router(
    portfolio_performance_router, prefix="/hub/api/v1/portfolio", tags=["hub-portfolio"]
)
app.include_router(portfolio_trades_router, prefix="/hub/api/v1/portfolio", tags=["hub-portfolio"])
app.include_router(flex_sync_router, prefix="/hub/api/v1/portfolio", tags=["hub-portfolio"])


@app.get("/hub/api/v1/docker-images", response_model=DockerImagesResponse, tags=["hub"])
def get_hub_docker_images() -> DockerImagesResponse:
    """Return the most recent host image inventory, including stale snapshots."""
    try:
        return read_docker_images_snapshot()
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=503, detail="Docker image snapshot is unavailable") from exc


def get_political_trades_repository() -> PoliticalTradesRepository:
    """Create a request-local ClickHouse repository."""

    return PoliticalTradesRepository.from_environment()


def get_india_candles_repository() -> IndiaCandlesRepository:
    """Create a request-local India candle repository."""

    return IndiaCandlesRepository.from_environment()


def get_india_observability_repository() -> IndiaObservabilityRepository:
    """Create a request-local India observability repository."""

    return IndiaObservabilityRepository.from_environment()


def get_india_hub_repository() -> IndiaHubRepository:
    """Create a request-local India Markets explorer repository."""

    return IndiaHubRepository.from_environment()


def get_political_observability_repository() -> PoliticalObservabilityRepository:
    """Create a request-local political observability repository."""

    return PoliticalObservabilityRepository.from_environment()


@lru_cache
def get_hub_overview_service() -> HubOverviewService:
    """Create the private web hub's cached ClickHouse reader."""

    return HubOverviewService(HubRepository.from_environment())


@lru_cache
def get_schema_map_service() -> SchemaMapService:
    """Create the cached v2 schema reader shared by the explorer and the release check."""

    return SchemaMapService(SchemaMapRepository.from_environment())


@app.get("/health", tags=["operations"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get(
    "/hub/api/v1/overview",
    response_model=HubOverview,
    tags=["hub"],
)
def get_hub_overview(
    service: Annotated[HubOverviewService, Depends(get_hub_overview_service)],
) -> HubOverview:
    """Return the private web hub's table inventory and schedule-aware health."""

    try:
        return service.get_overview()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="FactorLab data store is unavailable") from exc


@lru_cache
def get_catalog_service() -> CatalogService:
    """Create the data catalog on a session-free client that is safe to share across threads."""

    return CatalogService(
        ClickHouse.from_environment(autogenerate_session_id=False).client,
        get_hub_overview_service(),
    )


CatalogTableName = Annotated[str, Path(pattern=r"^[a-z_]+\.[a-z0-9_]+$", max_length=128)]


def _catalog_call(call):
    try:
        return call()
    except CatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="The data catalog is temporarily unavailable"
        ) from exc


def _rows_request(
    request: Request,
    sort: str | None,
    direction: str,
    limit: int,
    offset: int,
    start: str | None,
    end: str | None,
) -> RowsRequest:
    return RowsRequest(
        filters=parse_filters(request.query_params.multi_items()),
        sort=sort,
        descending=direction != "asc",
        limit=limit,
        offset=offset,
        start=parse_timestamp(start, "start") if start else None,
        end=parse_timestamp(end, "end") if end else None,
    )


@app.get("/hub/api/v1/catalog", response_model=CatalogIndex, tags=["hub-catalog"])
def get_catalog(service: Annotated[CatalogService, Depends(get_catalog_service)]) -> CatalogIndex:
    """Every v2 table and view with plain-language descriptions, coverage, and health."""

    return _catalog_call(service.index)


@app.get("/hub/api/v1/catalog/pipelines", response_model=PipelinesResponse, tags=["hub-catalog"])
def get_catalog_pipelines(
    service: Annotated[CatalogService, Depends(get_catalog_service)],
) -> PipelinesResponse:
    """Schedule-aware health of every collection pipeline over the last seven days."""

    return _catalog_call(service.pipelines)


@app.get("/hub/api/v1/monitoring/summary", response_model=Summary, tags=["hub-monitoring"])
def get_monitoring_summary(
    client: Annotated[object, Depends(monitoring_repository)],
    service: Annotated[CatalogService, Depends(get_catalog_service)],
) -> Summary:
    """One verdict for whether everything is working; failed checks read as unknown."""

    return SUMMARY_CACHE.get(lambda: build_summary(client, service))


@app.get(
    "/hub/api/v1/monitoring/collection-plan",
    response_model=CollectionPlan,
    tags=["hub-monitoring"],
)
def get_monitoring_collection_plan(
    client: Annotated[object, Depends(monitoring_repository)],
    service: Annotated[CatalogService, Depends(get_catalog_service)],
) -> CollectionPlan:
    """Per ingestion service: universe, resolution, cadence and the config it reports."""

    return _catalog_call(
        lambda: COLLECTION_PLAN_CACHE.get(lambda: build_collection_plan(client, service))
    )


@app.get(
    "/hub/api/v1/catalog/pipelines/{pipeline_id}/runs",
    response_model=PipelineRunsPage,
    tags=["hub-catalog"],
)
def get_catalog_pipeline_runs(
    service: Annotated[CatalogService, Depends(get_catalog_service)],
    pipeline_id: Annotated[str, Path(pattern=r"^[a-z0-9_]+$", max_length=64)],
    status: Literal["running", "success", "partial", "failed", "cancelled"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=5_000)] = 0,
) -> PipelineRunsPage:
    """Recent runs of one pipeline, newest first."""

    return _catalog_call(
        lambda: service.pipeline_runs(pipeline_id, status=status, limit=limit, offset=offset)
    )


@app.get(
    "/hub/api/v1/catalog/tables/{name}", response_model=CatalogTableDetail, tags=["hub-catalog"]
)
def get_catalog_table(
    service: Annotated[CatalogService, Depends(get_catalog_service)],
    name: CatalogTableName,
) -> CatalogTableDetail:
    """One table's description, columns, keys, relationships, writers, and preview policy."""

    return _catalog_call(lambda: service.table_detail(name))


@app.get("/hub/api/v1/catalog/tables/{name}/rows", response_model=RowsPage, tags=["hub-catalog"])
def get_catalog_rows(
    request: Request,
    service: Annotated[CatalogService, Depends(get_catalog_service)],
    name: CatalogTableName,
    sort: Annotated[str | None, Query(max_length=64)] = None,
    direction: Annotated[Literal["asc", "desc"], Query(alias="dir")] = "desc",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=5_000)] = 0,
    start: Annotated[str | None, Query(max_length=40)] = None,
    end: Annotated[str | None, Query(max_length=40)] = None,
) -> RowsPage:
    """A bounded, filtered page of rows; filters are ``f.<column>=<operator>:<value>``."""

    return _catalog_call(
        lambda: service.rows(
            name, _rows_request(request, sort, direction, limit, offset, start, end)
        )
    )


@app.get("/hub/api/v1/catalog/tables/{name}/rows.csv", tags=["hub-catalog"])
def get_catalog_rows_csv(
    request: Request,
    service: Annotated[CatalogService, Depends(get_catalog_service)],
    name: CatalogTableName,
    sort: Annotated[str | None, Query(max_length=64)] = None,
    direction: Annotated[Literal["asc", "desc"], Query(alias="dir")] = "desc",
    start: Annotated[str | None, Query(max_length=40)] = None,
    end: Annotated[str | None, Query(max_length=40)] = None,
) -> StreamingResponse:
    """Stream the filtered view as CSV, capped at FACTORLAB_CATALOG_CSV_MAX_ROWS (at most 10,000)."""

    filename, headers, body = _catalog_call(
        lambda: service.csv_export(name, _rows_request(request, sort, direction, 1, 0, start, end))
    )
    return StreamingResponse(
        body,
        media_type="text/csv; charset=utf-8",
        headers={
            **headers,
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/hub/api/v1/catalog/tables/{name}/stats", response_model=TableStats, tags=["hub-catalog"])
def get_catalog_stats(
    service: Annotated[CatalogService, Depends(get_catalog_service)],
    name: CatalogTableName,
    country: Annotated[str | None, Query(pattern=r"^[A-Z]{2}$")] = None,
) -> TableStats:
    """Null share, approximate distinct values, and ranges over the latest sample of rows."""

    return _catalog_call(lambda: service.stats(name, country))


@app.get(
    "/hub/api/v1/catalog/tables/{name}/activity", response_model=TableActivity, tags=["hub-catalog"]
)
def get_catalog_activity(
    service: Annotated[CatalogService, Depends(get_catalog_service)],
    name: CatalogTableName,
    grain: Literal["day", "month"] = "day",
    country: Annotated[str | None, Query(pattern=r"^[A-Z]{2}$")] = None,
) -> TableActivity:
    """Stored rows per day or month, and recent runs of the pipelines that write the table."""

    return _catalog_call(lambda: service.activity(name, grain, country))


@app.get(
    "/hub/api/v1/schema-map",
    response_model=SchemaMapResponse,
    tags=["hub"],
)
@app.get(
    "/hub/api/v1/schema-map/v2",
    response_model=SchemaMapResponse,
    tags=["hub"],
    include_in_schema=False,
)
def get_hub_schema_map(
    service: Annotated[SchemaMapService, Depends(get_schema_map_service)],
) -> SchemaMapResponse:
    """Every v2 table and view with plain-language descriptions and categorized logical links.

    ``/schema-map/v2`` is kept as an alias for bookmarks from before the legacy map was removed.
    """

    try:
        return service.get_schema_map()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Schema metadata is unavailable") from exc


@app.get(
    "/hub/api/v1/india/dashboard",
    response_model=IndiaDashboard,
    tags=["hub-india"],
)
def get_hub_india_dashboard(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    trading_date: date | None = None,
) -> IndiaDashboard:
    """Return India collection health for the private web hub."""

    return repository.get_dashboard(trading_date=trading_date or _india_today())


@app.get(
    "/hub/api/v1/india/instruments",
    response_model=IndiaHubInstrumentPage,
    tags=["hub-india"],
)
def list_hub_india_instruments(
    repository: Annotated[IndiaHubRepository, Depends(get_india_hub_repository)],
    trading_date: date | None = None,
    scope: Literal["all", "collecting", "historical", "not_configured"] = "all",
    search: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=250)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> IndiaHubInstrumentPage:
    """Return the India reference universe with collection and selected-day checks."""

    return repository.list_instruments(
        trading_date=trading_date or _india_today(),
        scope=scope,
        search=search,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/hub/api/v1/india/instruments/{listing_id}",
    response_model=IndiaHubInstrument,
    tags=["hub-india"],
)
def get_hub_india_instrument(
    listing_id: UUID,
    repository: Annotated[IndiaHubRepository, Depends(get_india_hub_repository)],
    trading_date: date | None = None,
) -> IndiaHubInstrument:
    """Return one instrument with its stored coverage and selected-day checks."""

    return repository.get_instrument(
        listing_id,
        trading_date=trading_date or _india_today(),
    )


@app.get(
    "/hub/api/v1/india/instruments/{listing_id}/candles",
    response_model=IndiaCandlesPage,
    tags=["hub-india"],
)
def list_hub_india_instrument_candles(
    listing_id: UUID,
    repository: Annotated[IndiaCandlesRepository, Depends(get_india_candles_repository)],
    trading_date: date | None = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> IndiaCandlesPage:
    """Return actual one-minute candle rows for one instrument and trading session."""

    return repository.list_candles(
        listing_id=listing_id,
        trading_date=trading_date or _india_today(),
        cursor=cursor,
        limit=limit,
    )


@app.get(
    "/hub/api/v1/india/instruments/{listing_id}/days",
    response_model=IndiaHubInstrumentDays,
    tags=["hub-india"],
)
def list_hub_india_instrument_days(
    listing_id: UUID,
    repository: Annotated[IndiaHubRepository, Depends(get_india_hub_repository)],
    date_from: date | None = None,
    date_to: date | None = None,
) -> IndiaHubInstrumentDays:
    """Return session-aware daily checks for one India instrument."""

    end = date_to or _india_today()
    start = date_from or default_india_history_range(end)[0]
    _validate_date_range(start, end)
    if (end - start).days > 120:
        raise HTTPException(
            status_code=422, detail="India instrument history cannot exceed 120 days"
        )
    return repository.list_instrument_days(
        listing_id,
        date_from=start,
        date_to=end,
    )


@app.get(
    "/api/v1/india/candles/1min",
    response_model=IndiaCandlesPage,
    tags=["india"],
    dependencies=[Depends(require_api_key)],
)
def list_india_candles_1min(
    repository: Annotated[IndiaCandlesRepository, Depends(get_india_candles_repository)],
    symbol: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9&._-]+$")
    ] = None,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> IndiaCandlesPage:
    """Return Indian one-minute OHLCV/OI candles, newest first."""

    if time_from and time_to and time_from > time_to:
        raise HTTPException(status_code=422, detail="time_from must be on or before time_to")
    return repository.list_candles(
        symbol=symbol,
        time_from=time_from,
        time_to=time_to,
        source=source,
        cursor=cursor,
        limit=limit,
    )


@app.get(
    "/api/v1/india/instruments",
    response_model=IndiaInstrumentsPage,
    tags=["india"],
    dependencies=[Depends(require_api_key)],
)
def list_india_instruments(
    repository: Annotated[IndiaCandlesRepository, Depends(get_india_candles_repository)],
    search: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    status: Annotated[
        str | None, Query(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9_-]+$")
    ] = None,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> IndiaInstrumentsPage:
    """Return the latest synchronized Indian instrument reference universe."""

    return repository.list_instruments(
        search=search,
        status=status,
        source=source,
        cursor=cursor,
        limit=limit,
    )


@app.get(
    "/api/v1/india/stats",
    response_model=IndiaMarketStats,
    tags=["india"],
    dependencies=[Depends(require_api_key)],
)
def get_india_stats(
    repository: Annotated[IndiaCandlesRepository, Depends(get_india_candles_repository)],
    date_from: date | None = None,
    date_to: date | None = None,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
) -> IndiaMarketStats:
    """Return overall instrument and one-minute candle coverage metrics."""

    _validate_date_range(date_from, date_to)
    return repository.get_stats(date_from=date_from, date_to=date_to, source=source)


@app.get(
    "/api/v1/india/stats/daily",
    response_model=IndiaDailyStatsPage,
    tags=["india"],
    dependencies=[Depends(require_api_key)],
)
def list_india_daily_stats(
    repository: Annotated[IndiaCandlesRepository, Depends(get_india_candles_repository)],
    date_from: date | None = None,
    date_to: date | None = None,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 90,
) -> IndiaDailyStatsPage:
    """Return one-minute candle coverage grouped by Indian trading date."""

    _validate_date_range(date_from, date_to)
    return repository.list_daily_stats(
        date_from=date_from,
        date_to=date_to,
        source=source,
        limit=limit,
    )


def _validate_date_range(date_from: date | None, date_to: date | None) -> None:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must be on or before date_to")


def _india_today() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


@app.get(
    "/api/v1/india/dashboard",
    response_model=IndiaDashboard,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_india_dashboard(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    trading_date: date | None = None,
) -> IndiaDashboard:
    """Return top-level collection, coverage, freshness, and anomaly cards."""

    return repository.get_dashboard(trading_date=trading_date or _india_today())


@app.get(
    "/api/v1/india/coverage",
    response_model=IndiaCoveragePage,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_india_coverage(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    trading_date: date | None = None,
    symbol: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9&._-]+$")
    ] = None,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
    status_filter: Annotated[
        Literal["complete", "partial", "missing"] | None, Query(alias="status")
    ] = None,
    min_coverage: Annotated[float | None, Query(ge=0, le=100)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> IndiaCoveragePage:
    """Return expected-versus-actual coverage for each active series."""

    return repository.list_coverage(
        trading_date=trading_date or _india_today(),
        symbol=symbol,
        source=source,
        status_filter=status_filter,
        min_coverage=min_coverage,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/india/collection/activity",
    response_model=IndiaCollectionActivity,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_india_collection_activity(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    ingestion_date: date | None = None,
) -> IndiaCollectionActivity:
    """Return rows physically collected on an Indian calendar date."""

    return repository.get_collection_activity(ingestion_date=ingestion_date or _india_today())


@app.get(
    "/api/v1/india/freshness",
    response_model=IndiaFreshnessPage,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_india_freshness(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    stale_after_seconds: Annotated[int, Query(ge=30, le=86400)] = 300,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
    status_filter: Annotated[
        Literal["live", "stale", "never_seen"] | None, Query(alias="status")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> IndiaFreshnessPage:
    """Return freshness state for every expected instrument/contract series."""

    return repository.list_freshness(
        stale_after_seconds=stale_after_seconds,
        source=source,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/india/gaps",
    response_model=IndiaGapsPage,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_india_gaps(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    trading_date: date | None = None,
    symbol: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9&._-]+$")
    ] = None,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> IndiaGapsPage:
    """Return contiguous missing one-minute ranges during the NSE session."""

    return repository.list_gaps(
        trading_date=trading_date or _india_today(),
        symbol=symbol,
        source=source,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/india/anomalies",
    response_model=IndiaAnomaliesPage,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_india_anomalies(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    trading_date: date | None = None,
    severity: Literal["warning", "critical"] | None = None,
    symbol: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9&._-]+$")
    ] = None,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
    stale_after_seconds: Annotated[int, Query(ge=30, le=86400)] = 300,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> IndiaAnomaliesPage:
    """Detect missing, stale, invalid, duplicate, flat, and extreme series."""

    return repository.list_anomalies(
        trading_date=trading_date or _india_today(),
        severity=severity,
        symbol=symbol,
        source=source,
        stale_after_seconds=stale_after_seconds,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/india/metrics/timeseries",
    response_model=IndiaMetricsSeries,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_india_metrics_timeseries(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    metric: Literal[
        "data_points",
        "unique_instruments",
        "unique_series",
        "coverage_percent",
        "ingestion_lag",
        "missing_points",
        "anomaly_count",
    ],
    group_by: Literal["hour", "day"],
    date_from: date,
    date_to: date,
    source: Annotated[
        str | None, Query(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    ] = None,
) -> IndiaMetricsSeries:
    """Return dashboard-ready operational metric points."""

    _validate_date_range(date_from, date_to)
    if (date_to - date_from).days > 366:
        raise HTTPException(status_code=422, detail="Metrics range cannot exceed 366 days")
    return repository.get_metrics(
        metric=metric,
        group_by=group_by,
        date_from=date_from,
        date_to=date_to,
        source=source,
    )


@app.get(
    "/api/v1/india/instruments/{listing_id}/summary",
    response_model=IndiaInstrumentSummary,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_india_instrument_summary(
    listing_id: UUID,
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
) -> IndiaInstrumentSummary:
    """Return instrument metadata, contracts, history, gaps, and anomaly summary."""

    return repository.get_instrument_summary(listing_id)


@app.get(
    "/api/v1/india/ingestion/runs",
    response_model=IndiaIngestionRunsPage,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_india_ingestion_runs(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    pipeline: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    source: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    status_filter: Annotated[
        Literal["running", "success", "partial", "failed", "cancelled"] | None,
        Query(alias="status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> IndiaIngestionRunsPage:
    """Return recent India ingestion jobs and their outcomes."""

    return repository.list_ingestion_runs(
        pipeline=pipeline,
        source=source,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/india/ingestion/runs/{run_id}",
    response_model=IndiaIngestionRun,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_india_ingestion_run(
    run_id: UUID,
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
) -> IndiaIngestionRun:
    """Return one ingestion run, including counts and any terminal error."""

    return repository.get_ingestion_run(run_id)


@app.get(
    "/api/v1/india/sources/status",
    response_model=IndiaSourceStatusPage,
    tags=["india-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_india_source_status(
    repository: Annotated[
        IndiaObservabilityRepository, Depends(get_india_observability_repository)
    ],
    stale_after_seconds: Annotated[int, Query(ge=30, le=86400)] = 600,
) -> IndiaSourceStatusPage:
    """Return latest run outcome and market-data freshness for each source pipeline."""

    return repository.list_source_status(stale_after_seconds=stale_after_seconds)


@app.get(
    "/hub/api/v1/political/dashboard",
    response_model=PoliticalDashboard,
    tags=["hub-political"],
)
def get_hub_political_dashboard(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    as_of_date: date | None = None,
) -> PoliticalDashboard:
    """Return political disclosure totals and quality metrics for the private hub."""

    return repository.get_dashboard(as_of_date=as_of_date or datetime.now(UTC).date())


@app.get(
    "/hub/api/v1/political/coverage",
    response_model=PoliticalCoveragePage,
    tags=["hub-political"],
)
def list_hub_political_coverage(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
) -> PoliticalCoveragePage:
    """Return political filing and entity-resolution coverage for the private hub."""

    return repository.list_coverage(year=year)


@app.get(
    "/hub/api/v1/political/metrics/timeseries",
    response_model=PoliticalMetricsSeries,
    tags=["hub-political"],
)
def get_hub_political_metrics_timeseries(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    metric: Literal[
        "filings",
        "trades",
        "unique_legislators",
        "unique_tickers",
        "amount_min",
        "late_disclosures",
        "unmatched_legislators",
    ],
    date_basis: Literal["filing", "transaction", "ingestion"],
    group_by: Literal["day", "month"],
    date_from: date,
    date_to: date,
) -> PoliticalMetricsSeries:
    """Return chart-ready political metrics for the private hub."""

    _validate_date_range(date_from, date_to)
    if (date_to - date_from).days > 3660:
        raise HTTPException(status_code=422, detail="Metrics range cannot exceed ten years")
    if metric == "filings" and date_basis == "transaction":
        raise HTTPException(status_code=422, detail="Filings have no transaction date")
    return repository.get_metrics(
        metric=metric,
        date_basis=date_basis,
        group_by=group_by,
        date_from=date_from,
        date_to=date_to,
    )


@app.get(
    "/hub/api/v1/political/trades",
    response_model=PoliticalTradesPage,
    tags=["hub-political"],
)
def list_hub_political_trades(
    repository: Annotated[PoliticalTradesRepository, Depends(get_political_trades_repository)],
    ticker: Annotated[
        str | None, Query(min_length=1, max_length=10, pattern=r"^[A-Za-z0-9.-]+$")
    ] = None,
    bioguide_id: Annotated[
        str | None, Query(min_length=7, max_length=7, pattern=r"^[A-Za-z0-9]+$")
    ] = None,
    chamber: Literal["house", "senate"] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PoliticalTradesPage:
    """Return political trades for the private hub disclosure explorer."""

    _validate_date_range(date_from, date_to)
    return repository.list_trades(
        ticker=ticker,
        bioguide_id=bioguide_id,
        chamber=chamber,
        date_from=date_from,
        date_to=date_to,
        cursor=cursor,
        limit=limit,
    )


@app.get(
    "/api/v1/political/dashboard",
    response_model=PoliticalDashboard,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_political_dashboard(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    as_of_date: date | None = None,
) -> PoliticalDashboard:
    """Return top-level political collection, matching, freshness, and quality cards."""

    return repository.get_dashboard(as_of_date=as_of_date or datetime.now(UTC).date())


@app.get(
    "/api/v1/political/coverage",
    response_model=PoliticalCoveragePage,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_political_coverage(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
) -> PoliticalCoveragePage:
    """Return filing parse and entity-resolution coverage by chamber."""

    return repository.list_coverage(year=year)


@app.get(
    "/api/v1/political/collection/activity",
    response_model=PoliticalCollectionActivity,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_political_collection_activity(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    ingestion_date: date | None = None,
) -> PoliticalCollectionActivity:
    """Return political filing and trade rows physically collected on a UTC date."""

    return repository.get_collection_activity(
        ingestion_date=ingestion_date or datetime.now(UTC).date()
    )


@app.get(
    "/api/v1/political/freshness",
    response_model=PoliticalFreshnessPage,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_political_freshness(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    stale_after_seconds: Annotated[int, Query(ge=300, le=31_536_000)] = 172800,
) -> PoliticalFreshnessPage:
    """Return freshness for political reference, filing, and trade datasets."""

    return repository.list_freshness(stale_after_seconds=stale_after_seconds)


@app.get(
    "/api/v1/political/anomalies",
    response_model=PoliticalAnomaliesPage,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_political_anomalies(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    date_from: date | None = None,
    date_to: date | None = None,
    severity: Literal["warning", "critical"] | None = None,
    anomaly_type: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> PoliticalAnomaliesPage:
    """Return unparsed, late, unmatched, and internally invalid disclosures."""

    _validate_date_range(date_from, date_to)
    return repository.list_anomalies(
        date_from=date_from,
        date_to=date_to,
        severity=severity,
        anomaly_type=anomaly_type,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/political/metrics/timeseries",
    response_model=PoliticalMetricsSeries,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_political_metrics_timeseries(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    metric: Literal[
        "filings",
        "trades",
        "unique_legislators",
        "unique_tickers",
        "amount_min",
        "late_disclosures",
        "unmatched_legislators",
    ],
    date_basis: Literal["filing", "transaction", "ingestion"],
    group_by: Literal["day", "month"],
    date_from: date,
    date_to: date,
) -> PoliticalMetricsSeries:
    """Return dashboard-ready political activity and quality metrics."""

    _validate_date_range(date_from, date_to)
    if (date_to - date_from).days > 3660:
        raise HTTPException(status_code=422, detail="Metrics range cannot exceed ten years")
    if metric == "filings" and date_basis == "transaction":
        raise HTTPException(status_code=422, detail="Filings have no transaction date")
    return repository.get_metrics(
        metric=metric,
        date_basis=date_basis,
        group_by=group_by,
        date_from=date_from,
        date_to=date_to,
    )


@app.get(
    "/api/v1/political/legislators",
    response_model=PoliticalLegislatorsPage,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_political_legislators(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    search: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    chamber: Literal["rep", "sen"] | None = None,
    state_code: Annotated[
        str | None, Query(alias="state", min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")
    ] = None,
    party: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
    in_office: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> PoliticalLegislatorsPage:
    """Search and page through canonical congressional legislators."""

    return repository.list_legislators(
        search=search,
        chamber=chamber,
        state_code=state_code.upper() if state_code else None,
        party=party,
        in_office=in_office,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/political/legislators/{bioguide_id}/summary",
    response_model=PoliticalLegislatorSummary,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_political_legislator_summary(
    bioguide_id: Annotated[str, Path(min_length=7, max_length=7, pattern=r"^[A-Za-z0-9]+$")],
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
) -> PoliticalLegislatorSummary:
    """Return one legislator with aggregated filing and trade activity."""

    return repository.get_legislator_summary(bioguide_id.upper())


@app.get(
    "/api/v1/political/tickers",
    response_model=PoliticalTickersPage,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_political_tickers(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    search: Annotated[str | None, Query(min_length=1, max_length=20)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> PoliticalTickersPage:
    """Return unique disclosed tickers with aggregate political-trade activity."""

    return repository.list_tickers(search=search, limit=limit, offset=offset)


@app.get(
    "/api/v1/political/tickers/{ticker}/summary",
    response_model=PoliticalTickerSummary,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_political_ticker_summary(
    ticker: Annotated[str, Path(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9.-]+$")],
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
) -> PoliticalTickerSummary:
    """Return ticker totals, leading legislators, and transaction-type mix."""

    return repository.get_ticker_summary(ticker.upper())


@app.get(
    "/api/v1/political/ingestion/runs",
    response_model=IndiaIngestionRunsPage,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_political_ingestion_runs(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    pipeline: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    source: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    status_filter: Annotated[
        Literal["running", "success", "partial", "failed", "cancelled"] | None,
        Query(alias="status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> IndiaIngestionRunsPage:
    """Return political ingestion run history."""

    return repository.list_ingestion_runs(
        pipeline=pipeline,
        source=source,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/political/ingestion/runs/{run_id}",
    response_model=IndiaIngestionRun,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def get_political_ingestion_run(
    run_id: UUID,
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
) -> IndiaIngestionRun:
    """Return one political ingestion run."""

    return repository.get_ingestion_run(run_id)


@app.get(
    "/api/v1/political/sources/status",
    response_model=PoliticalSourceStatusPage,
    tags=["political-observability"],
    dependencies=[Depends(require_api_key)],
)
def list_political_source_status(
    repository: Annotated[
        PoliticalObservabilityRepository, Depends(get_political_observability_repository)
    ],
    stale_after_seconds: Annotated[int, Query(ge=300, le=31_536_000)] = 172800,
) -> PoliticalSourceStatusPage:
    """Return political pipeline outcome and dataset freshness."""

    return repository.list_source_status(stale_after_seconds=stale_after_seconds)


@app.get(
    "/api/v1/political/trades",
    response_model=PoliticalTradesPage,
    tags=["political"],
    dependencies=[Depends(require_api_key)],
)
def list_political_trades(
    repository: Annotated[PoliticalTradesRepository, Depends(get_political_trades_repository)],
    ticker: Annotated[
        str | None, Query(min_length=1, max_length=10, pattern=r"^[A-Za-z0-9.-]+$")
    ] = None,
    bioguide_id: Annotated[
        str | None, Query(min_length=7, max_length=7, pattern=r"^[A-Za-z0-9]+$")
    ] = None,
    chamber: Literal["house", "senate"] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PoliticalTradesPage:
    """Return latest-version political trades in reverse chronological order."""

    if date_from and date_to and date_from > date_to:
        raise HTTPException(
            status_code=422,
            detail="date_from must be on or before date_to",
        )
    return repository.list_trades(
        ticker=ticker,
        bioguide_id=bioguide_id,
        chamber=chamber,
        date_from=date_from,
        date_to=date_to,
        cursor=cursor,
        limit=limit,
    )


# The image sets FACTORLAB_WEB_DIST; a checkout serves the locally built UI.
_default_web_dist = paths.home() / "components" / "web" / "dist"
_web_dist = FileSystemPath(os.getenv("FACTORLAB_WEB_DIST", str(_default_web_dist)))
if (_web_dist / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=_web_dist / "assets"), name="hub-assets")


def _hub_index() -> FileResponse:
    index = _web_dist / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=503, detail="FactorLab Hub frontend is not built")
    return FileResponse(index)


@app.get("/", include_in_schema=False)
def hub_home() -> FileResponse:
    return _hub_index()


@app.get("/roadmap", include_in_schema=False)
def hub_roadmap() -> FileResponse:
    return _hub_index()


@app.get("/ops", include_in_schema=False)
def hub_ops() -> FileResponse:
    return _hub_index()


@app.get("/docker-images", include_in_schema=False)
def hub_docker_images() -> FileResponse:
    return _hub_index()


@app.get("/monitoring", include_in_schema=False)
def hub_monitoring() -> FileResponse:
    return _hub_index()


@app.get("/portfolio", include_in_schema=False)
@app.get("/portfolio/trades", include_in_schema=False)
@app.get("/portfolio/risk", include_in_schema=False)
@app.get("/portfolio/performance", include_in_schema=False)
@app.get("/portfolio/themes", include_in_schema=False)
@app.get("/portfolio/strategies", include_in_schema=False)
@app.get("/portfolio/trade-names", include_in_schema=False)
def hub_portfolio() -> FileResponse:
    return _hub_index()


@app.get("/india", include_in_schema=False)
def hub_india_markets() -> FileResponse:
    return _hub_index()


@app.get("/india/instruments/{listing_id}", include_in_schema=False)
def hub_india_instrument(listing_id: UUID) -> FileResponse:
    return _hub_index()


@app.get("/us", include_in_schema=False)
def hub_us_markets() -> FileResponse:
    return _hub_index()


@app.get("/indexes", include_in_schema=False)
def hub_indexes() -> FileResponse:
    return _hub_index()


@app.get("/futures", include_in_schema=False)
def hub_futures() -> FileResponse:
    return _hub_index()


@app.get("/market-data", include_in_schema=False)
def hub_market_data() -> FileResponse:
    return _hub_index()


@app.get("/market-data/tickers/{listing_id}", include_in_schema=False)
def hub_ticker(listing_id: UUID) -> FileResponse:
    return _hub_index()


@app.get("/political", include_in_schema=False)
def hub_political_data() -> FileResponse:
    return _hub_index()


@app.get("/schema", include_in_schema=False)
def hub_schema_map() -> FileResponse:
    return _hub_index()


@app.get("/schema/v2", include_in_schema=False)
def hub_v2_schema_map() -> FileResponse:
    return _hub_index()


@app.get("/data", include_in_schema=False)
def hub_data_catalog() -> FileResponse:
    return _hub_index()


@app.get("/data/pipelines", include_in_schema=False)
def hub_data_pipelines() -> FileResponse:
    return _hub_index()


@app.get("/data/tables/{name}", include_in_schema=False)
def hub_data_table(name: CatalogTableName) -> FileResponse:
    return _hub_index()
