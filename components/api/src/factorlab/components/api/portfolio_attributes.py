"""Instrument attributes (sector, asset class, size, ...) that portfolio rows pivot by.

Rows are labelled on the server and grouped in the browser, so a new pivot dimension is
one ``Attribute`` here and no UI change. Every attribute sees the same resolved
instrument: the broker id (IBKR conid) or contract is first mapped to its canonical
listing (a derivative to its underlying), then the attribute classifies that listing.
Only ``asset_class`` looks at the contract itself. Classifications are current, not
point-in-time.

Every lookup is bounded to the requested listings (``listing_id IN``) and, for bars, to
at most ~100 calendar days; ClickHouse has OOMed on unbounded scans before.
"""

from __future__ import annotations

import itertools
import logging
import math
import statistics
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any, Protocol
from uuid import UUID

from factorlab.components.api.instruments import current_sector_sql
from factorlab.indexes import load_catalog
from factorlab.storage.v2_broker import BROKER_ALIAS_KIND
from factorlab.storage.v2_us import MEDIAN_DOLLAR_VOLUME_SQL, recent_daily_bars_sql

log = logging.getLogger(__name__)

NIL_UUID = "00000000-0000-0000-0000-000000000000"
Bucket = dict[str, str | None]
UNCLASSIFIED: Bucket = {"id": None, "label": "Unclassified"}
MULTI_SECTOR_ETF: Bucket = {"id": "etf", "label": "ETF / multi-sector"}
ETF_TYPES = {"etf", "etn", "ETF", "vol_etp"}
FUND_TYPES = {"mutual_fund", "fund", "FUND"}

GROUP_INSTRUMENT = "Instrument"
GROUP_CLASSIFICATION = "Classification"
GROUP_SIZE_STYLE = "Size & style"

# Daily bars come from the source-prioritised view; every read names its listings.
BARS_VIEW = "market.bars_best"
LISTINGS_FILTER = "listing_id IN {ids:Array(UUID)}"


class Reader(Protocol):
    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Instrument:
    """One portfolio row's instrument after identity resolution."""

    listing_id: str | None  # the canonical listing, or a derivative's underlying
    symbol: str  # upper-case trading symbol (the listing's when known)
    security_type: str  # ref.securities.security_type, else the broker product type
    contract_id: str | None = None  # the derivative itself, when the row is one
    contract_type: str = ""  # ref.contracts.contract_type ('future', 'call', 'put')
    product_type: str = ""  # the broker's product type ('STK', 'OPT', 'option', ...)
    exchange_code: str = ""  # ref.listings.exchange_code of ``listing_id``
    mic: str = ""
    listing_country: str = ""  # ref.listings.country_code of ``listing_id``


class Attribute(Protocol):
    id: str
    label: str
    group: str  # GROUP_INSTRUMENT, GROUP_CLASSIFICATION or GROUP_SIZE_STYLE
    ordinal: bool  # buckets are ordered sizes, not names
    description: str

    def buckets(self) -> list[Bucket]:
        """Every known bucket in display order; Unclassified is always last."""
        ...

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        """One ``{id, label}`` per instrument, in the same order."""
        ...


def _text(value: Any) -> str:
    """A ClickHouse string; FixedString columns may arrive as NUL-padded bytes."""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return str(value or "").replace("\x00", "").strip()


def _listing_ids(instruments: Sequence[Instrument]) -> list[str]:
    return sorted({item.listing_id for item in instruments if item.listing_id})


def _per_listing(
    instruments: Sequence[Instrument],
    found: dict[str, Bucket],
    fallback: Callable[[Instrument], Bucket] = lambda _item: UNCLASSIFIED,
) -> list[dict[str, Any]]:
    return [
        found[item.listing_id] if item.listing_id in found else fallback(item)
        for item in instruments
    ]


def _bucket(edges: Sequence[tuple[float, Bucket]], last: Bucket, value: float) -> Bucket:
    """The first bucket whose lower edge ``value`` reaches, else ``last``."""
    for edge, bucket in edges:
        if value >= edge:
            return bucket
    return last


def _is_fund(item: Instrument) -> bool:
    return item.security_type in ETF_TYPES or item.security_type in FUND_TYPES


# -- sector -------------------------------------------------------------------------


@cache
def _sector_etfs() -> dict[str, Bucket]:
    out: dict[str, Bucket] = {}
    for sector in load_catalog().sectors:
        value: Bucket = {"id": sector.sector_id, "label": sector.name}
        out[sector.cw_etf.upper()] = value
        out[sector.ew_etf.upper()] = value
    return out


class SectorAttribute:
    """Current GICS sector; sector ETFs take their sector, other ETFs one bucket."""

    id = "sector"
    label = "Sector"
    group = GROUP_CLASSIFICATION
    ordinal = False
    description = (
        "Current GICS sector. Sector SPDR and equal-weight ETFs take their sector; "
        "other ETFs are ETF / multi-sector. Derivatives use their underlying."
    )

    def buckets(self) -> list[Bucket]:
        sectors: list[Bucket] = [
            {"id": s.sector_id, "label": s.name} for s in load_catalog().sectors
        ]
        return [*sectors, MULTI_SECTOR_ETF, UNCLASSIFIED]

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        ids = _listing_ids(instruments)
        sectors: dict[str, Bucket] = {}
        if ids:
            for row in reader.query(
                # Never alias toString(x) AS x here: WHERE would compare the String alias.
                f"SELECT toString(listing_id) AS id, sector_id, sector "
                f"FROM ({current_sector_sql()}) WHERE listing_id IN {{ids:Array(UUID)}}",
                {"ids": ids},
            ):
                sectors[str(row["id"])] = {
                    "id": str(row["sector_id"]),
                    "label": str(row["sector"] or row["sector_id"]),
                }
        etfs = _sector_etfs()

        def fallback(item: Instrument) -> Bucket:
            if item.symbol in etfs:
                return etfs[item.symbol]
            if item.security_type in ETF_TYPES:
                return MULTI_SECTOR_ETF
            return UNCLASSIFIED

        return _per_listing(instruments, sectors, fallback)


# -- asset class --------------------------------------------------------------------

STOCK: Bucket = {"id": "stock", "label": "Stock"}
ETF_ETN: Bucket = {"id": "etf", "label": "ETF/ETN"}
ADR: Bucket = {"id": "adr", "label": "ADR"}
OPTION: Bucket = {"id": "option", "label": "Option"}
FUTURE: Bucket = {"id": "future", "label": "Future"}
BOND: Bucket = {"id": "bond", "label": "Bond"}
FUND: Bucket = {"id": "fund", "label": "Fund"}
OTHER: Bucket = {"id": "other", "label": "Other"}

# Contract kinds (ref.contracts.contract_type) and broker derivative product types.
OPTION_KINDS = {"call", "put", "option", "OPT", "FOP"}
FUTURE_KINDS = {"future", "FUT", "single_stock_future", "index_future", "vol_future"}
ASSET_CLASSES: dict[str, Bucket] = {
    **dict.fromkeys(("common", "preferred", "reit", "STK", "stock", "equity"), STOCK),
    **dict.fromkeys(ETF_TYPES, ETF_ETN),
    "adr": ADR,
    **dict.fromkeys(OPTION_KINDS, OPTION),
    **dict.fromkeys(FUTURE_KINDS, FUTURE),
    **dict.fromkeys(("bond", "BOND"), BOND),
    **dict.fromkeys(FUND_TYPES, FUND),
}


class AssetClassAttribute:
    """What the held instrument is; a derivative is an Option or Future, not its underlying."""

    id = "asset_class"
    label = "Asset class"
    group = GROUP_INSTRUMENT
    ordinal = False
    description = (
        "Stock, ETF/ETN, ADR, Option, Future, Bond or Fund, from the security type and, "
        "for derivatives, the contract itself."
    )

    def buckets(self) -> list[Bucket]:
        return [STOCK, ETF_ETN, ADR, OPTION, FUTURE, BOND, FUND, OTHER, UNCLASSIFIED]

    @staticmethod
    def of(item: Instrument) -> Bucket:
        for kind in (item.contract_type, item.product_type):
            if kind in OPTION_KINDS:
                return OPTION
            if kind in FUTURE_KINDS:
                return FUTURE
        if item.contract_id:
            return OTHER  # a contract of unknown kind is never its underlying's class
        if not item.security_type:
            return UNCLASSIFIED
        return ASSET_CLASSES.get(item.security_type, OTHER)

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        return [self.of(item) for item in instruments]


# -- exchange -----------------------------------------------------------------------

EXCHANGES: list[Bucket] = [
    {"id": "NYSE", "label": "New York Stock Exchange"},
    {"id": "NASDAQ", "label": "Nasdaq"},
    {"id": "NYSE American", "label": "NYSE American"},
    {"id": "NYSE Arca", "label": "NYSE Arca"},
    {"id": "Cboe BZX", "label": "Cboe BZX Exchange"},
    {"id": "NSE", "label": "National Stock Exchange of India"},
    {"id": "BSE", "label": "BSE"},
]


class ExchangeAttribute:
    """The listing's exchange (a derivative's underlying listing), named from ref.exchanges."""

    id = "exchange"
    label = "Exchange"
    group = GROUP_INSTRUMENT
    ordinal = False
    description = "Listing exchange; derivatives use their underlying's listing."

    def buckets(self) -> list[Bucket]:
        return [*EXCHANGES, UNCLASSIFIED]

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        codes = sorted({item.exchange_code for item in instruments if item.exchange_code})
        names = {str(bucket["id"]): str(bucket["label"]) for bucket in EXCHANGES}
        if codes:
            for row in reader.query(
                "SELECT exchange_code AS code, any(name) AS name FROM ref.exchanges FINAL "
                "WHERE exchange_code IN {codes:Array(String)} GROUP BY exchange_code",
                {"codes": codes},
            ):
                if _text(row.get("name")):
                    names[str(row["code"])] = _text(row["name"])
        return [
            {"id": item.exchange_code, "label": names.get(item.exchange_code, item.exchange_code)}
            if item.exchange_code
            else UNCLASSIFIED
            for item in instruments
        ]


# -- country ------------------------------------------------------------------------

COUNTRY_NAMES: dict[str, str] = {
    "US": "United States",
    "AR": "Argentina",
    "AU": "Australia",
    "BE": "Belgium",
    "BM": "Bermuda",
    "BR": "Brazil",
    "CA": "Canada",
    "CH": "Switzerland",
    "CN": "China",
    "DE": "Germany",
    "DK": "Denmark",
    "ES": "Spain",
    "FR": "France",
    "GB": "United Kingdom",
    "HK": "Hong Kong",
    "IE": "Ireland",
    "IL": "Israel",
    "IN": "India",
    "IT": "Italy",
    "JE": "Jersey",
    "JP": "Japan",
    "KR": "South Korea",
    "KY": "Cayman Islands",
    "LU": "Luxembourg",
    "MX": "Mexico",
    "NL": "Netherlands",
    "NO": "Norway",
    "PR": "Puerto Rico",
    "SE": "Sweden",
    "SG": "Singapore",
    "TW": "Taiwan",
    "UY": "Uruguay",
    "ZA": "South Africa",
}


def _country(code: str) -> Bucket:
    return {"id": code, "label": COUNTRY_NAMES.get(code, code)}


class CountryAttribute:
    """The issuer's country of domicile, else the listing's country."""

    id = "country"
    label = "Country"
    group = GROUP_CLASSIFICATION
    ordinal = False
    description = (
        "Issuer's country of domicile, else the listing's country. "
        "Derivatives use their underlying."
    )

    def buckets(self) -> list[Bucket]:
        # United States first, then by name.
        others = sorted(
            (code for code in COUNTRY_NAMES if code != "US"), key=COUNTRY_NAMES.__getitem__
        )
        return [_country("US"), *(_country(code) for code in others), UNCLASSIFIED]

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        ids = _listing_ids(instruments)
        domicile: dict[str, Bucket] = {}
        if ids:
            for row in reader.query(
                "SELECT toString(l.listing_id) AS id, "
                "toString(e.country_of_domicile) AS domicile "
                "FROM ref.listings AS l FINAL "
                "INNER JOIN ref.securities AS s FINAL ON s.security_id = l.security_id "
                "INNER JOIN (SELECT entity_id, country_of_domicile FROM ref.entities FINAL "
                "WHERE entity_id IN (SELECT entity_id FROM ref.securities FINAL "
                "WHERE security_id IN (SELECT security_id FROM ref.listings FINAL "
                "WHERE listing_id IN {ids:Array(UUID)}))) AS e ON e.entity_id = s.entity_id "
                "WHERE l.listing_id IN {ids:Array(UUID)}",
                {"ids": ids},
            ):
                code = _text(row.get("domicile")).upper()
                if len(code) == 2:
                    domicile[str(row["id"])] = _country(code)

        def fallback(item: Instrument) -> Bucket:
            code = item.listing_country.upper()
            return _country(code) if item.listing_id and len(code) == 2 else UNCLASSIFIED

        return _per_listing(instruments, domicile, fallback)


# -- index membership ---------------------------------------------------------------

SP500: Bucket = {"id": "sp500", "label": "S&P 500"}
R3K_EX_SP500: Bucket = {"id": "r3k_ex_sp500", "label": "Russell 3000 ex-S&P 500"}
NOT_IN_INDEX: Bucket = {"id": "none", "label": "Not in index"}


class IndexAttribute:
    """Current S&P 500 / Russell 3000 (IWV) membership."""

    id = "index"
    label = "Index"
    group = GROUP_CLASSIFICATION
    ordinal = False
    description = (
        "Current S&P 500 membership, else Russell 3000 (iShares IWV holdings). "
        "Derivatives use their underlying."
    )

    def buckets(self) -> list[Bucket]:
        return [SP500, R3K_EX_SP500, NOT_IN_INDEX, UNCLASSIFIED]

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        ids = _listing_ids(instruments)
        members: dict[str, set[str]] = {}
        if ids:
            for row in reader.query(
                "SELECT DISTINCT toString(listing_id) AS id, universe_id "
                "FROM ref.universe_membership FINAL "
                "WHERE universe_id IN ('sp500', 'r3k_iwv') AND listing_id IN {ids:Array(UUID)} "
                "AND effective_from <= today() AND effective_to IS NULL",
                {"ids": ids},
            ):
                members.setdefault(str(row["id"]), set()).add(str(row["universe_id"]))
        out: list[dict[str, Any]] = []
        for item in instruments:
            found = members.get(item.listing_id or "", set())
            if "sp500" in found:
                out.append(SP500)
            elif "r3k_iwv" in found:
                out.append(R3K_EX_SP500)
            elif item.listing_id:
                out.append(NOT_IN_INDEX)
            else:
                out.append(UNCLASSIFIED)
        return out


# -- size & style -------------------------------------------------------------------

MEGA: Bucket = {"id": "mega", "label": "Mega (>200B)"}
LARGE: Bucket = {"id": "large", "label": "Large (10–200B)"}
MID: Bucket = {"id": "mid", "label": "Mid (2–10B)"}
SMALL: Bucket = {"id": "small", "label": "Small (0.3–2B)"}
MICRO: Bucket = {"id": "micro", "label": "Micro (<0.3B)"}
ETF_FUND: Bucket = {"id": "etf", "label": "ETF / fund"}
MARKET_CAP_EDGES = ((200e9, MEGA), (10e9, LARGE), (2e9, MID), (0.3e9, SMALL))
PRICE_SESSIONS, PRICE_DAYS = 1, 14  # the last close within two weeks
SHARES_DAYS = 400  # shares outstanding older than this are stale


def market_cap_bucket(value: float) -> Bucket:
    if value > MARKET_CAP_EDGES[0][0]:
        return MEGA
    return _bucket(MARKET_CAP_EDGES[1:], MICRO, value)


class MarketCapAttribute:
    """Latest shares outstanding x last close, in the listing's currency."""

    id = "market_cap"
    label = "Market cap"
    group = GROUP_SIZE_STYLE
    ordinal = True
    description = (
        "Latest shares outstanding times the last close (listing currency, USD for US "
        "listings). ETFs and funds are one bucket; derivatives use their underlying."
    )

    def buckets(self) -> list[Bucket]:
        return [MEGA, LARGE, MID, SMALL, MICRO, ETF_FUND, UNCLASSIFIED]

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        ids = sorted({i.listing_id for i in instruments if i.listing_id and not _is_fund(i)})
        caps: dict[str, Bucket] = {}
        if ids:
            shares = {
                str(row["id"]): float(row["shares"])
                for row in reader.query(
                    "SELECT toString(listing_id) AS id, "
                    "argMax(shares_outstanding, as_of_date) AS shares "
                    "FROM fundamentals.shares_outstanding FINAL "
                    "WHERE listing_id IN {ids:Array(UUID)} "
                    f"AND as_of_date >= today() - {SHARES_DAYS} GROUP BY listing_id",
                    {"ids": ids},
                )
                if row.get("shares")
            }
            wanted = sorted(shares)
            if wanted:
                for row in reader.query(
                    "SELECT toString(listing_id) AS id, toFloat64(close) AS price FROM ("
                    + recent_daily_bars_sql(
                        table=BARS_VIEW,
                        where=LISTINGS_FILTER,
                        sessions=PRICE_SESSIONS,
                        days=PRICE_DAYS,
                    )
                    + ")",
                    {"ids": wanted},
                ):
                    price = row.get("price")
                    if price is not None and float(price) > 0:
                        caps[str(row["id"])] = market_cap_bucket(
                            shares[str(row["id"])] * float(price)
                        )
        return _per_listing(
            instruments, caps, lambda item: ETF_FUND if _is_fund(item) else UNCLASSIFIED
        )


LIQ_HIGH: Bucket = {"id": "gt1b", "label": ">1B"}
LIQ_MID: Bucket = {"id": "100m_1b", "label": "100M–1B"}
LIQ_LOW: Bucket = {"id": "10m_100m", "label": "10–100M"}
LIQ_THIN: Bucket = {"id": "lt10m", "label": "<10M"}
LIQUIDITY_EDGES = ((1e9, LIQ_HIGH), (100e6, LIQ_MID), (10e6, LIQ_LOW))
LIQUIDITY_SESSIONS, LIQUIDITY_DAYS = 20, 60  # 20 sessions fit in 60 days
LIQUIDITY_MIN_SESSIONS = 15


def liquidity_bucket(dollar_volume: float) -> Bucket:
    if dollar_volume > LIQUIDITY_EDGES[0][0]:
        return LIQ_HIGH
    return _bucket(LIQUIDITY_EDGES[1:], LIQ_THIN, dollar_volume)


class LiquidityAttribute:
    """Median daily dollar volume over the last 20 sessions."""

    id = "liquidity"
    label = "Liquidity"
    group = GROUP_SIZE_STYLE
    ordinal = True
    description = (
        "Median close x volume over the last 20 sessions (listing currency); fewer than "
        f"{LIQUIDITY_MIN_SESSIONS} sessions is Unclassified. Derivatives use their underlying."
    )

    def buckets(self) -> list[Bucket]:
        return [LIQ_HIGH, LIQ_MID, LIQ_LOW, LIQ_THIN, UNCLASSIFIED]

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        ids = _listing_ids(instruments)
        found: dict[str, Bucket] = {}
        if ids:
            for row in reader.query(
                f"SELECT toString(listing_id) AS id, {MEDIAN_DOLLAR_VOLUME_SQL} AS dollar_volume, "
                "count(toFloat64(close) * toFloat64(volume)) AS sessions FROM ("
                + recent_daily_bars_sql(
                    table=BARS_VIEW,
                    where=LISTINGS_FILTER,
                    sessions=LIQUIDITY_SESSIONS,
                    days=LIQUIDITY_DAYS,
                )
                + ") GROUP BY listing_id",
                {"ids": ids},
            ):
                value = row.get("dollar_volume")
                enough = int(row.get("sessions") or 0) >= LIQUIDITY_MIN_SESSIONS
                if enough and value is not None and math.isfinite(float(value)):
                    found[str(row["id"])] = liquidity_bucket(float(value))
        return _per_listing(instruments, found)


VOL_LOW: Bucket = {"id": "lt20", "label": "<20%"}
VOL_MID: Bucket = {"id": "20_35", "label": "20–35%"}
VOL_HIGH: Bucket = {"id": "35_50", "label": "35–50%"}
VOL_EXTREME: Bucket = {"id": "gt50", "label": ">50%"}
VOLATILITY_EDGES = ((0.50, VOL_EXTREME), (0.35, VOL_HIGH), (0.20, VOL_MID))
VOLATILITY_RETURNS, VOLATILITY_DAYS = 60, 100  # 61 closes fit in ~90 calendar days
VOLATILITY_MIN_RETURNS = 40
TRADING_DAYS = 252


def volatility_bucket(annualised: float) -> Bucket:
    if annualised > VOLATILITY_EDGES[0][0]:
        return VOL_EXTREME
    return _bucket(VOLATILITY_EDGES[1:], VOL_LOW, annualised)


def annualised_volatility(closes: Sequence[float]) -> float | None:
    """Sample stdev of daily log returns x sqrt(252); None below the minimum history.

    ``closes`` are in date order; a non-positive close breaks the series there.
    """
    returns = [
        math.log(after / before)
        for before, after in itertools.pairwise(closes)
        if before > 0 and after > 0
    ]
    if len(returns) < VOLATILITY_MIN_RETURNS:
        return None
    return statistics.stdev(returns) * math.sqrt(TRADING_DAYS)


class VolatilityAttribute:
    """Annualised volatility of daily log returns over the last 60 sessions."""

    id = "volatility"
    label = "Volatility"
    group = GROUP_SIZE_STYLE
    ordinal = True
    description = (
        "Annualised standard deviation of daily log returns over the last 60 sessions; "
        f"fewer than {VOLATILITY_MIN_RETURNS} returns is Unclassified. "
        "Derivatives use their underlying."
    )

    def buckets(self) -> list[Bucket]:
        return [VOL_LOW, VOL_MID, VOL_HIGH, VOL_EXTREME, UNCLASSIFIED]

    def classify(self, reader: Reader, instruments: Sequence[Instrument]) -> list[dict[str, Any]]:
        ids = _listing_ids(instruments)
        closes: dict[str, list[tuple[str, float]]] = {}
        if ids:
            for row in reader.query(
                "SELECT toString(listing_id) AS id, toString(trade_date) AS day, "
                "toFloat64(close) AS price FROM ("
                + recent_daily_bars_sql(
                    table=BARS_VIEW,
                    where=LISTINGS_FILTER,
                    sessions=VOLATILITY_RETURNS + 1,
                    days=VOLATILITY_DAYS,
                )
                + ") WHERE close IS NOT NULL",
                {"ids": ids},
            ):
                if row.get("price") is not None:
                    closes.setdefault(str(row["id"]), []).append(
                        (str(row["day"]), float(row["price"]))
                    )
        found: dict[str, Bucket] = {}
        for listing, series in closes.items():
            value = annualised_volatility([price for _day, price in sorted(series)])
            if value is not None:
                found[listing] = volatility_bucket(value)
        return _per_listing(instruments, found)


ATTRIBUTES: dict[str, Attribute] = {
    attribute.id: attribute
    for attribute in (
        AssetClassAttribute(),
        ExchangeAttribute(),
        SectorAttribute(),
        CountryAttribute(),
        IndexAttribute(),
        MarketCapAttribute(),
        LiquidityAttribute(),
        VolatilityAttribute(),
    )
}


def dimensions() -> list[dict[str, Any]]:
    return [
        {
            "id": attribute.id,
            "label": attribute.label,
            "group": attribute.group,
            "ordinal": attribute.ordinal,
            "description": attribute.description,
            "buckets": attribute.buckets(),
        }
        for attribute in ATTRIBUTES.values()
    ]


def parse_dims(value: str) -> list[str]:
    """``dims=sector,country`` -> known attribute ids; unknown names are ignored."""
    return [name for name in dict.fromkeys(value.split(",")) if name in ATTRIBUTES]


def _uuid(value: Any) -> str | None:
    text = str(value or "")
    if not text or text == NIL_UUID:
        return None
    try:
        return str(UUID(text))
    except ValueError:
        return None


def _ids(row: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """(listing_id, contract_id, vendor_id) from a broker row or a PnL detail."""
    listing, contract = _uuid(row.get("listing_id")), _uuid(row.get("contract_id"))
    vendor = str(row.get("vendor_id") or "") or None
    # PnL details carry one ``instrument`` key such as ``vendor_id:265598``.
    kind, _, value = str(row.get("instrument") or "").partition(":")
    if kind == "listing_id":
        listing = listing or _uuid(value)
    elif kind == "contract_id":
        contract = contract or _uuid(value)
    elif kind == "vendor_id" and value:
        vendor = vendor or value
    return listing, contract, vendor


def resolve(reader: Reader, rows: Sequence[dict[str, Any]]) -> list[Instrument]:
    """Map each row to its canonical listing with at most three bounded queries."""
    ids = [_ids(row) for row in rows]
    aliases: dict[tuple[str, str], tuple[str, str]] = {}
    by_kind: dict[str, set[str]] = {}
    for row, (listing, contract, vendor) in zip(rows, ids, strict=True):
        kind = BROKER_ALIAS_KIND.get(str(row.get("broker_code") or ""))
        if not listing and not contract and vendor and kind:
            by_kind.setdefault(kind, set()).add(vendor)
    for kind, values in by_kind.items():
        for alias in reader.query(
            "SELECT alias_value, target_kind, toString(target_id) AS target_id "
            "FROM ref.identifier_aliases FINAL "
            "WHERE alias_kind = {kind:String} AND alias_value IN {values:Array(String)} "
            "AND target_kind IN ('listing', 'contract') AND valid_from <= today() "
            "AND (valid_to IS NULL OR valid_to >= today()) "
            "ORDER BY alias_value, valid_from DESC",
            {"kind": kind, "values": sorted(values)},
        ):
            aliases.setdefault(
                (kind, str(alias["alias_value"])),
                (str(alias["target_kind"]), str(alias["target_id"])),
            )
    resolved: list[tuple[str | None, str | None]] = []
    for row, (listing, contract, vendor) in zip(rows, ids, strict=True):
        if not listing and not contract and vendor:
            kind = BROKER_ALIAS_KIND.get(str(row.get("broker_code") or ""), "")
            target_kind, target = aliases.get((kind, vendor), ("", ""))
            listing = target if target_kind == "listing" else None
            contract = target if target_kind == "contract" else None
        resolved.append((listing, contract))
    # Every contract's kind (for asset class); its underlying only where no listing is given.
    contracts = sorted({contract for _listing, contract in resolved if contract})
    contract_refs: dict[str, dict[str, Any]] = {}
    if contracts:
        contract_refs = {
            str(row["id"]): row
            for row in reader.query(
                "SELECT toString(contract_id) AS id, "
                "toString(underlying_listing_id) AS underlying_listing_id, contract_type "
                "FROM ref.contracts FINAL WHERE contract_id IN {ids:Array(UUID)}",
                {"ids": contracts},
            )
        }
    listings = [
        listing or _uuid(contract_refs.get(contract or "", {}).get("underlying_listing_id"))
        for listing, contract in resolved
    ]
    known: dict[str, dict[str, Any]] = {}
    wanted = sorted({listing for listing in listings if listing})
    if wanted:
        known = {
            str(row["listing_id"]): row
            for row in reader.query(
                "SELECT toString(l.listing_id) AS listing_id, l.trading_symbol AS symbol, "
                "s.security_type AS security_type, l.exchange_code AS exchange_code, "
                "toString(l.mic) AS listing_mic, toString(l.country_code) AS listing_country "
                "FROM ref.listings AS l FINAL "
                "LEFT JOIN ref.securities AS s FINAL ON s.security_id = l.security_id "
                "WHERE l.listing_id IN {ids:Array(UUID)}",
                {"ids": wanted},
            )
        }
    out: list[Instrument] = []
    for row, listing, (_given, contract) in zip(rows, listings, resolved, strict=True):
        ref = known.get(listing or "", {})
        product_type = str(row.get("product_type") or "")
        out.append(
            Instrument(
                listing_id=listing,
                symbol=str(ref.get("symbol") or row.get("trading_symbol") or "").upper(),
                security_type=str(ref.get("security_type") or product_type),
                contract_id=contract,
                contract_type=_text(contract_refs.get(contract or "", {}).get("contract_type")),
                product_type=product_type,
                exchange_code=_text(ref.get("exchange_code")),
                mic=_text(ref.get("listing_mic")),
                listing_country=_text(ref.get("listing_country")),
            )
        )
    return out


def enrich(
    reader: Reader, rows: Iterable[dict[str, Any]], dims: Sequence[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Rows with ``attributes = {dim: {id, label}}``, and the dims that failed to resolve.

    A failed lookup never fails the report: its dimension is named as unavailable and
    left off the rows, so the UI cannot mistake it for Unclassified.
    """
    rows = list(rows)
    if not dims or not rows:
        return rows, []
    try:
        instruments = resolve(reader, rows)
    except Exception:
        log.exception("portfolio instrument resolution failed")
        return rows, list(dims)
    values: dict[str, list[dict[str, Any]]] = {}
    failed: list[str] = []
    for name in dims:
        try:
            values[name] = ATTRIBUTES[name].classify(reader, instruments)
        except Exception:
            log.exception("portfolio attribute %s failed", name)
            failed.append(name)
    enriched = [
        {
            **row,
            "attributes": {
                **(row.get("attributes") or {}),
                **{name: found[index] for name, found in values.items()},
            },
        }
        for index, row in enumerate(rows)
    ]
    return enriched, failed


INSTRUMENT_KEYS: tuple[str, ...] = (
    "broker_code",
    "listing_id",
    "contract_id",
    "vendor_id",
    "trading_symbol",
    "product_type",
)


def label_rows(
    reader: Reader, rows: Sequence[dict[str, Any]], dims: Sequence[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Each row's ``attributes``, resolving every distinct instrument once.

    For long row lists (trades, orders) where many rows share an instrument; the
    returned list is parallel to ``rows``. A dimension that failed is left out.
    """
    keys = [tuple(str(row.get(key) or "") for key in INSTRUMENT_KEYS) for row in rows]
    unique = list(dict.fromkeys(keys))
    labelled, failed = enrich(
        reader, [dict(zip(INSTRUMENT_KEYS, key, strict=True)) for key in unique], dims
    )
    found = {key: row.get("attributes") or {} for key, row in zip(unique, labelled, strict=True)}
    return [found[key] for key in keys], failed


def parse_bucket(value: str) -> tuple[str, str | None] | None:
    """``bucket=sector:45`` -> ("sector", "45"); ``sector:`` is Unclassified; else None."""
    name, separator, bucket = value.partition(":")
    if not separator or name not in ATTRIBUTES:
        return None
    return name, bucket or None


def pivot_groups[T](
    rows: Sequence[T], attributes: Sequence[dict[str, Any]], dim: str
) -> list[tuple[dict[str, Any], list[T]]]:
    """Rows per bucket of ``dim`` in the dimension's display order, Unclassified last."""
    groups: dict[str | None, tuple[dict[str, Any], list[T]]] = {}
    for row, labels in zip(rows, attributes, strict=True):
        value = labels.get(dim) or UNCLASSIFIED
        groups.setdefault(value["id"], (value, []))[1].append(row)
    rank = {bucket["id"]: index for index, bucket in enumerate(ATTRIBUTES[dim].buckets())}
    return sorted(
        groups.values(),
        key=lambda item: (
            item[0]["id"] is None,
            rank.get(item[0]["id"], len(rank)),
            str(item[0]["label"]),
        ),
    )
