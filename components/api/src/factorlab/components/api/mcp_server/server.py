"""Build the FactorLab MCP server: instructions, tools and the HTTP app."""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from typing import Annotated

import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from factorlab.components.api.instruments import PriceRange
from factorlab.components.api.mcp_server.auth import CALLER_KEY
from factorlab.components.api.mcp_server.guard import DEFAULT_ROWS, MAX_ROWS, QueryRejected
from factorlab.components.api.mcp_server.tools import SnapshotDataset, Tools

LOGGER = logging.getLogger("factorlab.mcp.tools")
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)

INSTRUCTIONS = """\
FactorLab is a quant research platform. Its ClickHouse v2 warehouse has one database per \
namespace: ref (issuers, securities, listings, contracts, aliases, universes, calendars), \
market (bars, quotes, FX, futures), fundamentals (SEC filings, XBRL line items, shares \
outstanding), alt (US congressional trades and filings), derived (factors, index levels and \
weights), broker (IBKR positions, NAV metrics, executions, Flex statement rows), book \
(strategies and trade tags), risk, meta (ingestion runs, coverage, source status) and \
research (point-in-time views).

How to work:
1. Start with list_tables / describe_table; do not guess column names.
2. Market data is keyed by canonical UUIDs. Resolve tickers, ISINs or IBKR conids with \
resolve_instrument and filter on listing_id (and country_code, the first sorting-key column). \
Vendor IDs live only in ref.identifier_aliases.
3. Most tables are ReplacingMergeTree: read them with FINAL (or argMax(col, version) GROUP BY \
key), otherwise superseded versions are counted too. raw.* is not available.
4. bar_time is the bar open in UTC; trade_date is the exchange-local session date; \
resolution is one of '1min', '5min', '15min', '30min', '1h', 'daily', 'weekly', 'monthly' \
(and '5s'); several vendors (source) can store the same bar, so filter or group by source. \
Prices are Decimal.
5. Point-in-time: as_of_time is when FactorLab knew a row; backtests filter as_of_time <= \
the simulated date. Parameterized views take it directly, e.g. \
SELECT * FROM research.bars(asof_date='2025-06-30') WHERE ...
6. Queries run read-only with limits (30 s, 500 MB memory, bounded scan) and return at most \
1000 rows. Aggregate in SQL instead of pulling raw rows; for a wide scan (market.bars \
without listing_id and a time range) run estimate_query first.
7. Prefer the domain tools (get_bars, portfolio_*, data_freshness) when they answer the \
question; they apply FactorLab's own business rules (source choice, snapshot manifests, \
schedule-aware freshness).
"""


def caller_of(ctx: Context | None) -> str:
    """The verified Access identity for this request, or ``local`` over stdio."""

    try:
        request = ctx.request_context.request if ctx is not None else None
    except ValueError:
        request = None
    state = getattr(request, "state", None)
    return str(getattr(state, CALLER_KEY, None) or "local")


async def _call(name: str, ctx: Context | None, fn: Callable[[], str]) -> str:
    caller = caller_of(ctx)
    started = time.monotonic()
    outcome = "ok"
    try:
        return await anyio.to_thread.run_sync(fn)
    except QueryRejected as exc:
        outcome = "rejected"
        raise ToolError(str(exc)) from exc
    except Exception:
        outcome = "error"
        LOGGER.exception("mcp tool failed", extra={"tool": name, "caller": caller})
        raise ToolError(f"{name} failed unexpectedly; the error was logged.") from None
    finally:
        LOGGER.info(
            "mcp tool call",
            extra={
                "tool": name,
                "caller": caller,
                "outcome": outcome,
                "duration_ms": round((time.monotonic() - started) * 1000),
            },
        )


def build_server(tools_factory: Callable[[], Tools], *, version: str = "") -> MCPServer:
    """Register every tool; ``tools_factory`` is called lazily on first use."""

    server = MCPServer(name="factorlab", instructions=INSTRUCTIONS, version=version)
    tools = functools.cache(tools_factory)

    @server.tool(annotations=READ_ONLY)
    async def list_tables(
        namespace: Annotated[
            str, Field(description="Optional database, e.g. 'market' or 'broker'; empty = all")
        ] = "",
        ctx: Context | None = None,
    ) -> str:
        """List FactorLab's ClickHouse tables with row counts, freshness and a one-line summary."""
        return await _call("list_tables", ctx, lambda: tools().list_tables(namespace))

    @server.tool(annotations=READ_ONLY)
    async def describe_table(
        name: Annotated[str, Field(description="Qualified table name, e.g. 'market.bars'")],
        ctx: Context | None = None,
    ) -> str:
        """Columns, types, descriptions, sorting/partition keys, relationships and how to query a table."""
        return await _call("describe_table", ctx, lambda: tools().describe_table(name))

    @server.tool(annotations=READ_ONLY)
    async def resolve_instrument(
        query: Annotated[
            str, Field(description="Ticker, ISIN, IBKR conid, company name or a UUID")
        ],
        country: Annotated[str, Field(description="Optional ISO country, e.g. 'US', 'IN'")] = "",
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        ctx: Context | None = None,
    ) -> str:
        """Find listings and contracts and their canonical IDs (listing_id, security_id, entity_id)."""
        return await _call(
            "resolve_instrument", ctx, lambda: tools().resolve_instrument(query, country, limit)
        )

    @server.tool(annotations=READ_ONLY)
    async def run_query(
        sql: Annotated[
            str,
            Field(
                description="One ClickHouse SELECT or WITH query. No SETTINGS, FORMAT, INTO or "
                "write statements. Use FINAL on ReplacingMergeTree tables."
            ),
        ],
        max_rows: Annotated[int, Field(ge=1, le=MAX_ROWS)] = DEFAULT_ROWS,
        ctx: Context | None = None,
    ) -> str:
        """Run one read-only SQL query against ClickHouse (bounded time, memory and rows)."""
        caller = caller_of(ctx)
        return await _call("run_query", ctx, lambda: tools().run_query(sql, max_rows, caller))

    @server.tool(annotations=READ_ONLY)
    async def estimate_query(
        sql: Annotated[str, Field(description="The SELECT/WITH query to estimate")],
        ctx: Context | None = None,
    ) -> str:
        """Estimate parts, rows and marks a query would read (EXPLAIN ESTIMATE) without running it."""
        caller = caller_of(ctx)
        return await _call("estimate_query", ctx, lambda: tools().estimate_query(sql, caller))

    @server.tool(annotations=READ_ONLY)
    async def get_bars(
        instrument: Annotated[str, Field(description="Ticker symbol or listing_id")],
        range: Annotated[
            PriceRange,
            Field(description="1d/5d = minute bars; longer ranges = daily bars"),
        ] = "1y",
        country: Annotated[str, Field(description="ISO country to disambiguate a ticker")] = "",
        ctx: Context | None = None,
    ) -> str:
        """OHLCV price history for one listing, from its best stored source (no vendor mixing)."""
        return await _call("get_bars", ctx, lambda: tools().get_bars(instrument, range, country))

    @server.tool(annotations=READ_ONLY)
    async def portfolio_accounts(ctx: Context | None = None) -> str:
        """Broker accounts FactorLab tracks, with owner, mode and base currency."""
        return await _call("portfolio_accounts", ctx, lambda: tools().portfolio_accounts())

    @server.tool(annotations=READ_ONLY)
    async def portfolio_snapshot(
        account_id: Annotated[
            str, Field(description="Account ID; empty = the only real account")
        ] = "",
        broker_code: Annotated[str, Field(description="e.g. 'ibkr'")] = "",
        dataset: SnapshotDataset = "positions",
        ctx: Context | None = None,
    ) -> str:
        """Latest broker snapshot of positions, account metrics (NAV, margin) or open orders."""
        return await _call(
            "portfolio_snapshot",
            ctx,
            lambda: tools().portfolio_snapshot(account_id, broker_code, dataset),
        )

    @server.tool(annotations=READ_ONLY)
    async def portfolio_executions(
        account_id: Annotated[
            str, Field(description="Account ID; empty = the only real account")
        ] = "",
        broker_code: str = "",
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
        ctx: Context | None = None,
    ) -> str:
        """Broker fills, newest first."""
        return await _call(
            "portfolio_executions",
            ctx,
            lambda: tools().portfolio_executions(account_id, broker_code, limit, offset),
        )

    @server.tool(annotations=READ_ONLY)
    async def data_freshness(
        market: Annotated[str, Field(description="Optional market, e.g. 'US' or 'IN'")] = "",
        problems_only: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Ingestion pipeline and data-source health, judged against each pipeline's schedule."""
        return await _call(
            "data_freshness", ctx, lambda: tools().data_freshness(market, problems_only)
        )

    @server.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return server


def http_app(server: MCPServer, *, allowed_hosts: list[str]) -> ASGIApp:
    """Stateless JSON Streamable HTTP at ``/mcp``, with the Host header allowlist."""

    return server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=[],
        ),
        host="0.0.0.0",  # noqa: S104 - only used to pick defaults; security is explicit above
    )
