"""Read-only shared test profiles and broker-account portfolio views."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from factorlab.calendars.us import NY
from factorlab.clickhouse import ClickHouse, rows

from .portfolio_attributes import dimensions, enrich, parse_dims
from .source_health import broker_snapshot_stale

router = APIRouter()


class ItemsPage(BaseModel):
    items: list[dict[str, Any]]


class ExecutionPage(ItemsPage):
    limit: int
    offset: int
    has_more: bool


class SnapshotPage(ItemsPage):
    snapshot_time: datetime | None
    age_seconds: float | None
    source_channel: str | None
    simulated: bool
    freshness: Literal["not_reported", "fresh", "stale"]
    # Pivot dimensions (``dims=``) that could not be resolved for these rows.
    unavailable_dimensions: list[str] = []


class AccountSummary(BaseModel):
    account: dict[str, Any]
    balances: SnapshotPage


class EquityPoint(BaseModel):
    t: datetime
    value: str


EquityRange = Literal["1m", "3m", "ytd", "1y", "max"]


class EquityHistory(BaseModel):
    currency: str | None
    range: EquityRange
    resolution: Literal["hour", "day"]
    points: list[EquityPoint]
    basis: str


EQUITY_DAYS: dict[str, int | None] = {"1m": 31, "3m": 92, "ytd": None, "1y": 366, "max": None}


def year_start_new_york(now: datetime | None = None) -> datetime:
    """Midnight on 1 January, New York time, of the current New York year, in UTC."""
    local = (now or datetime.now(UTC)).astimezone(NY)
    return local.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


class PortfolioRepository:
    def __init__(self, client: Any) -> None:
        self.client = client

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return rows(
            self.client.query(
                sql,
                parameters=parameters or {},
                settings={
                    "readonly": 2,
                    "max_execution_time": 5,
                    "max_result_rows": 20000,
                    "result_overflow_mode": "throw",
                },
            )
        )

    def profiles(self) -> list[dict[str, Any]]:
        return self.query(
            "SELECT user_id, display_name, active FROM ref.app_users FINAL ORDER BY display_name, user_id"
        )

    def accounts(self, user_id: str = "") -> list[dict[str, Any]]:
        users = {str(user["user_id"]): user for user in self.profiles()}
        if user_id not in ("", "unassigned") and user_id not in users:
            raise HTTPException(404, "Profile not found")
        owners = {
            (owner["broker_code"], owner["account_id"]): owner
            for owner in self.query(
                "SELECT broker_code, account_id, user_id, simulated FROM ref.broker_account_owners FINAL"
            )
        }
        # base_currency and booking_country are FixedString columns and arrive as bytes;
        # str(b"SGD") would be "b'SGD'" and silently break currency matching downstream.
        registered = {
            (account["broker_code"], account["account_id"]): {
                **account,
                **{
                    field: account[field].rstrip(b"\0").decode("ascii", "replace")
                    for field in ("base_currency", "booking_country")
                    if isinstance(account.get(field), bytes)
                },
            }
            for account in self.query(
                "SELECT broker_code, account_id, account_mode, base_currency, booking_country, active FROM ref.broker_accounts FINAL"
            )
        }
        discovered = self.query(
            "SELECT broker_code, account_id, argMax(account_mode, observed_at) AS account_mode FROM ("
            "SELECT broker_code, account_id, account_mode, snapshot_time AS observed_at FROM broker.account_state_snapshot "
            "UNION ALL SELECT broker_code, account_id, account_mode, snapshot_time FROM broker.positions_snapshot "
            "UNION ALL SELECT broker_code, account_id, account_mode, snapshot_time FROM broker.open_orders_snapshot "
            "UNION ALL SELECT broker_code, account_id, account_mode, exec_time FROM broker.executions"
            ") GROUP BY broker_code, account_id"
        )
        for account in discovered:
            registered.setdefault((account["broker_code"], account["account_id"]), account)
        result = []
        for key, account in sorted(registered.items()):
            owner = owners.get(key)
            profile_id = str(owner["user_id"]) if owner else None
            if user_id == "unassigned" and profile_id is not None:
                continue
            if user_id not in ("", "unassigned") and profile_id != user_id:
                continue
            result.append(
                {
                    **account,
                    "user_id": profile_id,
                    "display_name": users.get(profile_id or "", {}).get(
                        "display_name", "Unassigned"
                    ),
                    "simulated": bool(owner["simulated"])
                    if owner
                    else str(key[1]).startswith("SIM_"),
                }
            )
        return result

    def account(self, broker_code: str, account_id: str, user_id: str = "") -> dict[str, Any]:
        for account in self.accounts(user_id):
            if (account["broker_code"], account["account_id"]) == (broker_code, account_id):
                return account
        raise HTTPException(404, "Account not found for selected profile")

    def snapshot(self, account: dict[str, Any], dataset: str) -> SnapshotPage:
        tables = {
            "positions": "broker.positions_snapshot",
            "account_state": "broker.account_state_snapshot",
            "open_orders": "broker.open_orders_snapshot",
        }
        table = tables[dataset]
        params = {
            "broker": account["broker_code"],
            "account": account["account_id"],
            "dataset": dataset,
        }
        manifests = self.query(
            "SELECT parseDateTime64BestEffort(JSONExtractString(snapshot, 'snapshot_time'), 3, 'UTC') AS snapshot_time, "
            "JSONExtractString(snapshot, 'source_channel') AS source_channel FROM meta.ingestion_runs FINAL "
            "ARRAY JOIN JSONExtractArrayRaw(metadata_json, 'broker_snapshots') AS snapshot "
            "WHERE pipeline IN ('ibkr_broker_snapshot', 'ibkr_broker_simulation', 'broker.flex_activity:ibkr') "
            "AND status != 'running' "
            "AND JSONExtractString(snapshot, 'broker_code') = {broker:String} "
            "AND JSONExtractString(snapshot, 'account_id') = {account:String} "
            "AND JSONExtractString(snapshot, 'dataset') = {dataset:String} "
            "ORDER BY snapshot_time DESC, started_at DESC LIMIT 1",
            params,
        )
        if not manifests:
            manifests = self.query(
                f"SELECT snapshot_time, source_channel FROM {table} FINAL "
                "WHERE broker_code = {broker:String} AND account_id = {account:String} "
                "ORDER BY snapshot_time DESC LIMIT 1",
                params,
            )
        if not manifests:
            return SnapshotPage(
                items=[],
                snapshot_time=None,
                age_seconds=None,
                source_channel=None,
                simulated=bool(account["simulated"]),
                freshness="not_reported",
            )
        latest = manifests[0]
        stamp = latest["snapshot_time"]
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        items = self.query(
            f"SELECT * FROM {table} FINAL WHERE broker_code = {{broker:String}} AND account_id = {{account:String}} "
            "AND snapshot_time = {at:DateTime64(3, 'UTC')} AND source_channel = {channel:String}",
            {**params, "at": stamp, "channel": latest["source_channel"]},
        )
        now = datetime.now(UTC)
        age = max(0, (now - stamp).total_seconds())
        return SnapshotPage(
            items=items,
            snapshot_time=stamp,
            age_seconds=age,
            source_channel=latest["source_channel"],
            simulated=bool(account["simulated"]),
            freshness="stale" if broker_snapshot_stale(stamp, now) else "fresh",
        )

    def equity(self, account: dict[str, Any], window: EquityRange) -> EquityHistory:
        """Net liquidation over time: the last account-wide base-currency value per bucket.

        Uses the same row the account page shows (no segment, base currency only), so values
        are never summed across currencies or segments.
        """
        currency = account.get("base_currency") or None
        resolution: Literal["hour", "day"] = "hour" if window == "1m" else "day"
        basis = "Last broker-reported net liquidation per bucket, account-wide in the base currency"
        if not currency:
            return EquityHistory(
                currency=None,
                range=window,
                resolution=resolution,
                points=[],
                basis="No base currency is registered for this account",
            )
        days = EQUITY_DAYS[window]
        bucket = (
            "toStartOfHour(snapshot_time)"
            if resolution == "hour"
            else "toStartOfDay(snapshot_time)"
        )
        start: datetime | None = (
            year_start_new_york()
            if window == "ytd"
            else None
            if days is None
            else datetime.now(UTC) - timedelta(days=days)
        )
        since = "" if start is None else "AND snapshot_time >= {since:DateTime64(3, 'UTC')} "
        params: dict[str, Any] = {
            "broker": account["broker_code"],
            "account": account["account_id"],
            "currency": currency,
        }
        if start is not None:
            params["since"] = start
        found = self.query(
            f"SELECT {bucket} AS t, argMax(value_num, snapshot_time) AS value "
            "FROM broker.account_state_snapshot FINAL "
            "WHERE broker_code = {broker:String} AND account_id = {account:String} "
            "AND (metric_canonical = 'net_liquidation' OR metric = 'NetLiquidation') "
            "AND segment = '' AND currency = {currency:String} AND value_num IS NOT NULL "
            f"{since}GROUP BY t ORDER BY t",
            params,
        )
        points = []
        for row in found:
            stamp = row["t"]
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=UTC)
            value = row["value"]
            points.append(
                EquityPoint(
                    t=stamp, value=format(value, "f") if isinstance(value, Decimal) else str(value)
                )
            )
        return EquityHistory(
            currency=currency, range=window, resolution=resolution, points=points, basis=basis
        )

    def executions(self, account: dict[str, Any], *, limit: int, offset: int) -> ExecutionPage:
        items = self.query(
            "SELECT * FROM broker.executions FINAL WHERE broker_code = {broker:String} "
            "AND account_id = {account:String} ORDER BY exec_time DESC, exec_id DESC "
            "LIMIT {limit:UInt32} OFFSET {offset:UInt32}",
            {
                "broker": account["broker_code"],
                "account": account["account_id"],
                "limit": limit + 1,
                "offset": offset,
            },
        )
        return ExecutionPage(
            items=items[:limit], limit=limit, offset=offset, has_more=len(items) > limit
        )


def repository() -> Iterator[PortfolioRepository]:
    db = None
    try:
        db = ClickHouse.from_environment()
        yield PortfolioRepository(db.client)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            503,
            "Portfolio data is unavailable. Check database access and required portfolio migrations.",
        ) from exc
    finally:
        if db is not None:
            db.close()


Repo = Annotated[PortfolioRepository, Depends(repository)]
ProfileFilter = Annotated[str, Query(max_length=36)]


def validate_profile_filter(value: str) -> str:
    if value in ("", "unassigned"):
        return value
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise HTTPException(422, "user_id must be a UUID or unassigned") from exc


@router.get("/profiles", response_model=ItemsPage)
def profiles(repo: Repo) -> ItemsPage:
    return ItemsPage(items=repo.profiles())


@router.get("/accounts", response_model=ItemsPage)
def accounts(repo: Repo, user_id: ProfileFilter = "") -> ItemsPage:
    return ItemsPage(items=repo.accounts(validate_profile_filter(user_id)))


@router.get("/accounts/{broker_code}/{account_id}/summary", response_model=AccountSummary)
def summary(
    repo: Repo, broker_code: str, account_id: str, user_id: ProfileFilter = ""
) -> AccountSummary:
    account = repo.account(broker_code, account_id, validate_profile_filter(user_id))
    return AccountSummary(account=account, balances=repo.snapshot(account, "account_state"))


@router.get("/accounts/{broker_code}/{account_id}/equity", response_model=EquityHistory)
def equity(
    repo: Repo,
    broker_code: str,
    account_id: str,
    user_id: ProfileFilter = "",
    range: EquityRange = "3m",
) -> EquityHistory:
    return repo.equity(
        repo.account(broker_code, account_id, validate_profile_filter(user_id)), range
    )


@router.get("/dimensions", response_model=ItemsPage)
def pivot_dimensions() -> ItemsPage:
    """Attributes rows can be pivoted by (``dims=``), each with its buckets in display order."""
    return ItemsPage(items=dimensions())


@router.get("/accounts/{broker_code}/{account_id}/positions", response_model=SnapshotPage)
def positions(
    repo: Repo,
    broker_code: str,
    account_id: str,
    user_id: ProfileFilter = "",
    dims: Annotated[str, Query(max_length=200)] = "",
) -> SnapshotPage:
    """``dims=sector`` labels each row with ``attributes.sector`` for pivoting."""
    page = repo.snapshot(
        repo.account(broker_code, account_id, validate_profile_filter(user_id)), "positions"
    )
    names = parse_dims(dims)
    if not names:
        return page
    items, failed = enrich(repo, page.items, names)
    return page.model_copy(update={"items": items, "unavailable_dimensions": failed})


@router.get("/accounts/{broker_code}/{account_id}/open-orders", response_model=SnapshotPage)
def open_orders(
    repo: Repo, broker_code: str, account_id: str, user_id: ProfileFilter = ""
) -> SnapshotPage:
    return repo.snapshot(
        repo.account(broker_code, account_id, validate_profile_filter(user_id)), "open_orders"
    )


@router.get("/accounts/{broker_code}/{account_id}/executions", response_model=ExecutionPage)
def executions(
    repo: Repo,
    broker_code: str,
    account_id: str,
    user_id: ProfileFilter = "",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> ExecutionPage:
    return repo.executions(
        repo.account(broker_code, account_id, validate_profile_filter(user_id)),
        limit=limit,
        offset=offset,
    )
