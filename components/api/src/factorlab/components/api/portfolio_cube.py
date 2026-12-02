"""Pivot cells for the Trades views: every filtered trade or order, grouped by all fields at once.

The web pivot groups these cells by any rows/columns layout, so its counts and results cover
full matching history rather than the loaded page. A cell is one combination of the row
fields (side, account, holding period, product type, currency, the three tags) and the
requested ``dims`` attributes; money stays per currency, account mode and simulation.

``filter=side:long,short;sector:45,~`` (``~`` = Unclassified/Untagged, the web pivot's URL
format) narrows the listed rows after the cells are built, so the pivot's filter chips can
still offer every value.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any

from pydantic import BaseModel

NULL_KEY = "~"
ZERO = Decimal(0)
# Holding period buckets; the web field uses the same ids and thresholds (days).
HOLDING = (("lt1w", 7), ("1w-1m", 31), ("1m-6m", 183), ("gt6m", None))


def parse_filter(value: str) -> dict[str, set[str | None]]:
    """``side:long;sector:45,~`` -> {"side": {"long"}, "sector": {"45", None}}."""
    out: dict[str, set[str | None]] = {}
    for part in value.split(";"):
        name, separator, keys = part.partition(":")
        name = name.strip()
        if not separator or not name:
            continue
        out[name] = {None if key == NULL_KEY else key for key in keys.split(",") if key}
    return out


def holding_bucket(opened: datetime, closed: datetime | None, now: datetime) -> str:
    days = ((closed or now) - opened).total_seconds() / 86_400
    for bucket, limit in HOLDING:
        if limit is None or days < limit:
            return bucket
    return HOLDING[-1][0]


def keep(coordinates: dict[str, str | None], filters: dict[str, set[str | None]]) -> bool:
    """True when the row passes every filter on a field it has (unknown fields are ignored)."""
    return all(
        coordinates[name] in wanted for name, wanted in filters.items() if name in coordinates
    )


def with_attributes(
    base: dict[str, str | None], attributes: dict[str, dict[str, Any]], dims: list[str]
) -> dict[str, str | None]:
    return {**base, **{dim: (attributes.get(dim) or {}).get("id") for dim in dims}}


def _attrs(attributes: dict[str, dict[str, Any]], dims: list[str]) -> dict[str, dict[str, Any]]:
    unclassified = {"id": None, "label": "Unclassified"}
    return {dim: attributes.get(dim) or unclassified for dim in dims}


class TradeCell(BaseModel):
    """Trades sharing every field value; money in ``currency`` only."""

    attributes: dict[str, dict[str, Any]]
    direction: str
    broker_code: str
    account_id: str
    holding: str
    product_type: str
    currency: str
    account_mode: str
    simulated: bool
    theme_id: str | None
    strategy_id: str | None
    trade_name_id: str | None
    open: int = 0
    closed: int = 0
    # Closed trades with a known realized result, and how many of those won or lost.
    valued: int = 0
    wins: int = 0
    losses: int = 0
    realized: str = "0"
    # Σ net of the valued closed trades; null if any is unknown (or none is valued).
    net: str | None = None
    # Σ unrealized of the open trades; null if any is unknown (or none is open).
    unrealized: str | None = None


def trade_coordinates(row: Any, dims: list[str], now: datetime) -> dict[str, str | None]:
    return with_attributes(
        {
            "side": row.direction,
            "account": row.account_id,
            "holding": holding_bucket(row.opened_at, row.closed_at, now),
            "asset_type": row.product_type.lower() or None,
            "currency": row.currency,
            "theme": row.theme_id,
            "strategy": row.strategy_id,
            "trade_name": row.trade_name_id,
        },
        row.attributes,
        dims,
    )


def trade_cells(rows: list[Any], dims: list[str], now: datetime) -> list[TradeCell]:
    """Trades grouped by every field; realized/net/unrealized as exact decimal strings."""
    groups: dict[tuple[Any, ...], tuple[TradeCell, list[Any]]] = {}
    for row in rows:
        coordinates = trade_coordinates(row, dims, now)
        key = (
            *coordinates.values(),
            row.broker_code,
            row.account_mode,
            row.simulated,
        )
        if key not in groups:
            groups[key] = (
                TradeCell(
                    attributes=_attrs(row.attributes, dims),
                    direction=row.direction,
                    broker_code=row.broker_code,
                    account_id=row.account_id,
                    holding=str(coordinates["holding"]),
                    product_type=row.product_type,
                    currency=row.currency,
                    account_mode=row.account_mode,
                    simulated=row.simulated,
                    theme_id=row.theme_id,
                    strategy_id=row.strategy_id,
                    trade_name_id=row.trade_name_id,
                ),
                [],
            )
        groups[key][1].append(row)
    out: list[TradeCell] = []
    with localcontext() as context:
        context.prec = 64
        for cell, members in groups.values():
            opened = [row for row in members if row.status == "open"]
            closed = [row for row in members if row.status == "closed"]
            valued = [row for row in closed if row.realized is not None]
            realized = [Decimal(row.realized) for row in valued]
            nets = [row.net for row in valued]
            unrealized = [row.unrealized for row in opened]
            out.append(
                cell.model_copy(
                    update={
                        "open": len(opened),
                        "closed": len(closed),
                        "valued": len(valued),
                        "wins": sum(value > 0 for value in realized),
                        "losses": sum(value < 0 for value in realized),
                        "realized": str(sum(realized, ZERO)),
                        "net": _total(nets) if valued else None,
                        "unrealized": _total(unrealized) if opened else None,
                    }
                )
            )
    return out


def _total(values: list[str | None]) -> str | None:
    if any(value is None for value in values):
        return None
    return str(sum((Decimal(value) for value in values if value is not None), ZERO))


class OrderCell(BaseModel):
    """Orders sharing every field value, counted by tag status."""

    attributes: dict[str, dict[str, Any]]
    side: str
    broker_code: str
    account_id: str
    product_type: str
    currency: str
    account_mode: str
    simulated: bool
    theme_id: str | None
    strategy_id: str | None
    trade_name_id: str | None
    orders: int = 0
    tagged: int = 0
    untagged: int = 0
    not_taggable: int = 0


def order_side(side: str) -> str | None:
    """Buy or sell; an order with fills on both sides is neither."""
    sides = {"buy" if part.strip().upper() == "BUY" else "sell" for part in side.split(",")}
    return sides.pop() if len(sides) == 1 else None


def order_coordinates(row: Any, dims: list[str]) -> dict[str, str | None]:
    return with_attributes(
        {
            "side": order_side(row.side),
            "account": row.account_id,
            "asset_type": row.product_type.lower() or None,
            "currency": row.currency,
            "theme": row.theme_id,
            "strategy": row.strategy_id,
            "trade_name": row.trade_name_id,
        },
        row.attributes,
        dims,
    )


def order_cells(rows: list[Any], dims: list[str]) -> list[OrderCell]:
    groups: dict[tuple[Any, ...], OrderCell] = {}
    for row in rows:
        coordinates = order_coordinates(row, dims)
        key = (*coordinates.values(), row.broker_code, row.account_mode, row.simulated)
        cell = groups.get(key)
        if cell is None:
            cell = groups[key] = OrderCell(
                attributes=_attrs(row.attributes, dims),
                side=coordinates["side"] or "mixed",
                broker_code=row.broker_code,
                account_id=row.account_id,
                product_type=row.product_type,
                currency=row.currency,
                account_mode=row.account_mode,
                simulated=row.simulated,
                theme_id=row.theme_id,
                strategy_id=row.strategy_id,
                trade_name_id=row.trade_name_id,
            )
        cell.orders += 1
        setattr(cell, row.tag_status, getattr(cell, row.tag_status) + 1)
    return list(groups.values())


def narrow[T](
    rows: list[T], coordinates: Callable[[T], dict[str, str | None]], value: str
) -> list[T]:
    """Rows passing ``filter=``; an empty filter keeps everything."""
    filters = parse_filter(value)
    return [row for row in rows if keep(coordinates(row), filters)] if filters else rows
