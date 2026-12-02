"""The MCP tools' logic: thin, synchronous wrappers over the api's catalog and repositories.

Each method returns compact text for the model. ``server.py`` registers them as async MCP
tools and runs them in a worker thread, because the ClickHouse client is blocking.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from factorlab.components.api.catalog import CatalogService
from factorlab.components.api.catalog_query import CatalogError
from factorlab.components.api.hub import HubOverviewService, HubRepository
from factorlab.components.api.instruments import Instrument, InstrumentRepository, PriceRange
from factorlab.components.api.mcp_server import format as fmt
from factorlab.components.api.mcp_server.guard import DEFAULT_ROWS, QueryRejected, QueryRunner
from factorlab.components.api.portfolio import PortfolioRepository

SnapshotDataset = Literal["positions", "account_state", "open_orders"]
REPLACING_ENGINES = ("ReplacingMergeTree", "ReplicatedReplacingMergeTree")
MAX_BARS = 2000


@dataclass
class Backend:
    """The services one MCP process shares across requests."""

    runner: QueryRunner
    catalog: CatalogService
    instruments: InstrumentRepository
    portfolio: PortfolioRepository

    @classmethod
    def from_client(cls, client: Any) -> Backend:
        return cls(
            runner=QueryRunner(client),
            catalog=CatalogService(client, HubOverviewService(HubRepository(client))),
            instruments=InstrumentRepository(client),
            portfolio=PortfolioRepository(client),
        )


class Tools:
    def __init__(self, backend: Backend) -> None:
        self.backend = backend

    # discovery --------------------------------------------------------------

    def list_tables(self, namespace: str = "") -> str:
        index = _catalog(self.backend.catalog.index)
        wanted = namespace.strip().lower()
        namespaces = [item for item in index.namespaces if not wanted or item.id == wanted]
        if wanted and not namespaces:
            known = ", ".join(item.id for item in index.namespaces)
            raise QueryRejected(f"Unknown namespace {namespace!r}. Known namespaces: {known}.")
        header = "\n".join(
            f"## {item.id}: {item.title} ({item.table_count} tables, {item.view_count} views, "
            f"{item.stored_rows:,} rows) - {item.summary}"
            for item in namespaces
        )
        names = {item.id for item in namespaces}
        tables = [item for item in index.tables if item.namespace in names]
        body = fmt.table(
            ["table", "kind", "rows", "last_data_at", "status", "title", "summary"],
            [
                [
                    item.name,
                    item.kind,
                    item.stored_rows,
                    item.last_data_at,
                    item.status,
                    item.title,
                    _short(item.summary, 160),
                ]
                for item in tables
            ],
            note="call describe_table for columns, keys and how to query a table",
        )
        return f"{header}\n\n{body}"

    def describe_table(self, name: str) -> str:
        detail = _catalog(lambda: self.backend.catalog.table_detail(name.strip()))
        replacing = detail.engine.startswith(REPLACING_ENGINES)
        lines = [
            f"# {detail.name} - {detail.title}",
            (
                f"{detail.kind}, engine {detail.engine}, {detail.stored_rows:,} rows, "
                f"{detail.bytes_on_disk:,} bytes; data {detail.first_data_at or '?'} .. "
                f"{detail.last_data_at or '?'}; status {detail.status} ({detail.status_reason})"
            ),
            "",
            detail.summary,
        ]
        if detail.design_notes:
            lines += ["", f"Design notes: {detail.design_notes}"]
        lines += [f"Note: {note}" for note in detail.notes]
        lines += [
            "",
            f"Sorting key: {detail.keys.sorting_key or '-'}",
            f"Partition key: {detail.keys.partition_key or '-'}",
            *(f"- {text}" for text in detail.keys.explanation),
        ]
        if replacing:
            lines.append(
                f"Read with `FROM {detail.name} FINAL` (or argMax(..., version) GROUP BY key): "
                "unmerged older versions of a row are otherwise counted twice."
            )
        lines.append("")
        lines.append(
            fmt.table(
                ["column", "type", "key", "description"],
                [
                    [
                        column.name,
                        column.type,
                        "sort"
                        if column.in_sorting_key
                        else "part"
                        if column.in_partition_key
                        else "",
                        _short(column.description or "", 220),
                    ]
                    for column in detail.column_details
                ],
            )
        )
        if detail.related:
            lines += ["", "Relationships:"]
            lines += [
                f"- {item.column} -> {item.table}.{item.target_column}"
                if item.direction == "out"
                else f"- {item.table}.{item.column} -> {item.target_column}"
                for item in detail.related
            ]
        if detail.writers:
            lines += [
                "",
                "Written by: " + ", ".join(f"{w.label} ({w.schedule})" for w in detail.writers),
            ]
        sort_keys = [k.strip() for k in (detail.keys.sorting_key or "").split(",") if k.strip()]
        filters = " AND ".join(f"{key} = ..." for key in sort_keys[:2]) or "1"
        lines += [
            "",
            "Example: SELECT * FROM "
            + detail.name
            + (" FINAL" if replacing else "")
            + f" WHERE {filters} LIMIT 20",
        ]
        return "\n".join(lines)

    def resolve_instrument(self, query: str, country: str = "", limit: int = 20) -> str:
        items = self._search(query, country, limit)
        if not items:
            return f"No instrument matches {query!r}. Try a different ticker, ISIN, conid or name."
        return fmt.records(
            [
                {
                    "kind": item.kind,
                    "symbol": item.symbol,
                    "name": item.name,
                    "country": item.country,
                    "exchange": item.exchange,
                    "type": item.instrument_type,
                    "active": item.active,
                    "configured": item.configured,
                    "listing_id": item.listing_id,
                    "id": item.id,
                    "security_id": item.security_id,
                    "entity_id": item.entity_id,
                    "expiry": item.expiry,
                    "sector": item.sector,
                }
                for item in items
            ],
            note="market data is keyed by listing_id (contracts by id = contract_id)",
        )

    # query ------------------------------------------------------------------

    def run_query(self, sql: str, max_rows: int, caller: str) -> str:
        result = self.backend.runner.run(sql, tool="run_query", caller=caller, max_rows=max_rows)
        return fmt.table(
            result.columns, result.rows, truncated=result.truncated, stats=result.stats
        )

    def estimate_query(self, sql: str, caller: str) -> str:
        checked = self.backend.runner.validate(sql)
        result = self.backend.runner.run(
            f"EXPLAIN ESTIMATE {checked}",
            tool="estimate_query",
            caller=caller,
            max_rows=100,
            validate=False,
        )
        return fmt.table(
            result.columns,
            result.rows,
            note="rows = rows ClickHouse expects to read after primary-key and partition pruning",
        )

    # domain -----------------------------------------------------------------

    def get_bars(self, instrument: str, range_: PriceRange = "1y", country: str = "") -> str:
        listing = self._listing(instrument, country)
        history = _catalog(lambda: self.backend.instruments.prices(listing.listing_id, range_))
        bars = history.bars[-MAX_BARS:]
        header = (
            f"{listing.symbol} ({listing.name}, {listing.country}/{listing.exchange}) "
            f"listing_id={listing.listing_id} range={range_} resolution={history.resolution} "
            f"source={history.source or '-'}"
            + (" (daily bars rolled up from minute bars)" if history.derived else "")
        )
        if not bars:
            return header + "\nNo bars are stored for this range."
        cut = len(history.bars) - len(bars)
        return (
            header
            + "\n"
            + fmt.table(
                ["t", "open", "high", "low", "close", "volume"],
                [[b.t, b.open, b.high, b.low, b.close, b.volume] for b in bars],
                note=f"oldest {cut} bars omitted" if cut else None,
            )
        )

    def portfolio_accounts(self) -> str:
        accounts = _catalog(self.backend.portfolio.accounts)
        return fmt.records(
            [
                {
                    "broker_code": a.get("broker_code"),
                    "account_id": a.get("account_id"),
                    "account_mode": a.get("account_mode"),
                    "base_currency": a.get("base_currency"),
                    "owner": a.get("display_name"),
                    "simulated": a.get("simulated"),
                    "active": a.get("active"),
                }
                for a in accounts
            ]
        )

    def portfolio_snapshot(
        self, account_id: str = "", broker_code: str = "", dataset: SnapshotDataset = "positions"
    ) -> str:
        account = self._account(account_id, broker_code)
        page = _catalog(lambda: self.backend.portfolio.snapshot(account, dataset))
        header = (
            f"{account['broker_code']}/{account['account_id']} {dataset}: snapshot "
            f"{page.snapshot_time.isoformat() if page.snapshot_time else 'never'} "
            f"({page.freshness}, channel {page.source_channel or '-'})"
        )
        if not page.items:
            return header + "\nNo rows in the latest snapshot."
        keep = _SNAPSHOT_COLUMNS.get(dataset)
        items = [
            {k: v for k, v in item.items() if keep is None or k in keep} for item in page.items
        ]
        return header + "\n" + fmt.records(items)

    def portfolio_executions(
        self, account_id: str = "", broker_code: str = "", limit: int = 50, offset: int = 0
    ) -> str:
        account = self._account(account_id, broker_code)
        page = _catalog(
            lambda: self.backend.portfolio.executions(
                account, limit=max(1, min(limit, 500)), offset=max(0, offset)
            )
        )
        items = [{k: v for k, v in item.items() if k in _EXECUTION_COLUMNS} for item in page.items]
        return fmt.records(
            items,
            note=f"newest first; has_more={page.has_more}"
            + (f"; offset={offset}" if offset else ""),
        )

    def data_freshness(self, market: str = "", problems_only: bool = False) -> str:
        response = _catalog(self.backend.catalog.pipelines)
        wanted = market.strip().upper()
        cards = [
            card
            for card in response.pipelines
            if (not wanted or card.market.upper() == wanted)
            and (not problems_only or card.status not in ("ok", "not_expected", "not_configured"))
        ]
        sources = [
            item
            for item in response.sources
            if (not wanted or item.country_code.upper() == wanted)
            and (not problems_only or item.problem or item.stale)
        ]
        pipelines = fmt.table(
            [
                "pipeline",
                "market",
                "source",
                "status",
                "reason",
                "last_started",
                "last_status",
                "runs_24h",
                "problems_24h",
                "rows_24h",
            ],
            [
                [
                    card.id,
                    card.market,
                    card.source,
                    card.status,
                    _short(card.status_reason, 200),
                    card.last_started_at,
                    card.last_status,
                    card.runs_24h,
                    card.problem_24h,
                    card.rows_24h,
                ]
                for card in cards
            ],
        )
        source_table = fmt.table(
            ["country", "source", "status", "stale", "checked_at", "detail"],
            [
                [s.country_code, s.source, s.status, s.stale, s.checked_at, _short(s.detail, 200)]
                for s in sources
            ],
        )
        return f"Pipelines (judged against their own schedules):\n{pipelines}\n\nSources:\n{source_table}"

    # helpers ----------------------------------------------------------------

    def _search(self, query: str, country: str, limit: int) -> list[Instrument]:
        text = query.strip()
        if not text:
            raise QueryRejected("Give a ticker, ISIN, conid, name or listing_id.")
        page = _catalog(
            lambda: self.backend.instruments.inventory(
                text, country.strip().upper(), "", "", "all", "all", max(1, min(limit, 50)), 0
            )
        )
        exact = text.upper()
        # Exact symbol matches first, then active and configured listings.
        return sorted(
            page.items,
            key=lambda item: (
                item.symbol.upper() != exact,
                item.kind != "listing",
                not item.active,
                not item.configured,
            ),
        )

    def _listing(self, instrument: str, country: str) -> Instrument:
        text = instrument.strip()
        try:
            listing_id = UUID(text)
        except ValueError:
            listing_id = None
        if listing_id is not None:
            return _catalog(lambda: self.backend.instruments.instrument("listing", listing_id))
        candidates = [
            item
            for item in self._search(text, country, 20)
            if item.kind == "listing" and item.symbol.upper() == text.upper()
        ]
        active = [item for item in candidates if item.active] or candidates
        if len(active) == 1:
            return active[0]
        if not active:
            raise QueryRejected(
                f"No listing has the symbol {instrument!r}. Use resolve_instrument to find it."
            )
        options = ", ".join(f"{i.country}/{i.exchange} {i.listing_id}" for i in active[:8])
        raise QueryRejected(
            f"{instrument!r} matches several listings ({options}). Pass country or a listing_id."
        )

    def _account(self, account_id: str, broker_code: str) -> dict[str, Any]:
        accounts = _catalog(self.backend.portfolio.accounts)
        matches = [
            a
            for a in accounts
            if (not account_id or a["account_id"] == account_id)
            and (not broker_code or a["broker_code"] == broker_code)
        ]
        if not account_id and len(matches) > 1:
            real = [a for a in matches if not a.get("simulated")]
            matches = real if len(real) == 1 else matches
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise QueryRejected("No such account. Call portfolio_accounts to list them.")
        names = ", ".join(f"{a['broker_code']}/{a['account_id']}" for a in matches)
        raise QueryRejected(f"Several accounts match ({names}); pass account_id.")


_SNAPSHOT_COLUMNS: dict[str, set[str]] = {
    "positions": {
        "trading_symbol",
        "product_type",
        "currency",
        "position",
        "avg_cost",
        "market_price",
        "market_value",
        "unrealized_pnl",
        "realized_pnl_ytd",
        "market_value_usd",
        "listing_id",
        "contract_id",
        "vendor_id",
    },
    "account_state": {
        "metric",
        "metric_canonical",
        "segment",
        "currency",
        "value_num",
        "value_text",
    },
}
_EXECUTION_COLUMNS = {
    "exec_time",
    "exec_id",
    "order_id",
    "trading_symbol",
    "side",
    "quantity",
    "price",
    "exchange",
    "commission",
    "commission_ccy",
    "realized_pnl",
    "order_ref",
    "listing_id",
    "contract_id",
    "vendor_id",
}


def _short(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _catalog(call: Any) -> Any:
    """Run an api service call, turning its HTTP/catalog errors into tool errors."""

    try:
        return call()
    except QueryRejected:
        raise
    except CatalogError as exc:
        raise QueryRejected(str(exc)) from exc
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        if isinstance(detail, str) and getattr(exc, "status_code", 500) < 500:
            raise QueryRejected(detail) from exc
        raise


__all__ = ["DEFAULT_ROWS", "Backend", "Tools"]
