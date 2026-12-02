"""Classifiers added to the pivot registry: buckets, edge cases and query bounds."""

import math
import re

import pytest

from factorlab.components.api.portfolio_attributes import (
    ATTRIBUTES,
    UNCLASSIFIED,
    annualised_volatility,
    dimensions,
    enrich,
    liquidity_bucket,
    market_cap_bucket,
    resolve,
    volatility_bucket,
)
from factorlab.storage.v2_us import recent_daily_bars_sql

AAPL = "11111111-1111-1111-1111-111111111111"
SPY = "22222222-2222-2222-2222-222222222222"
TSM = "33333333-3333-3333-3333-333333333333"
SMALLCO = "44444444-4444-4444-4444-444444444444"
TCS = "55555555-5555-5555-5555-555555555555"
BOND = "66666666-6666-6666-6666-666666666666"
WARRANT = "77777777-7777-7777-7777-777777777777"
CALL = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
FUT = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
ODD = "cccccccc-cccc-cccc-cccc-cccccccccccc"

LISTINGS = {
    # id: (symbol, security_type, exchange_code, mic, country)
    AAPL: ("AAPL", "common", "NASDAQ", b"XNAS", b"US"),
    SPY: ("SPY", "etf", "NYSE Arca", b"ARCX", b"US"),
    TSM: ("TSM", "adr", "NYSE", b"XNYS", b"US"),
    SMALLCO: ("SMOL", "common", "XOTC", b"\x00\x00\x00\x00", b"US"),
    TCS: ("TCS", "common", "NSE", b"XNSE", b"IN"),
    BOND: ("T 4 30", "bond", "", b"\x00\x00\x00\x00", b"\x00\x00"),
    WARRANT: ("ABCW", "warrant", "NASDAQ", b"XNAS", b"US"),
}
CONTRACTS = {CALL: (AAPL, "call"), FUT: (AAPL, "future"), ODD: (AAPL, "")}


def row(listing=None, contract=None, product_type="", symbol=""):
    return {
        "listing_id": listing,
        "contract_id": contract,
        "product_type": product_type,
        "trading_symbol": symbol,
    }


def closes(volatility: float, count: int = 61) -> list[float]:
    """A price path whose daily log returns alternate +/-r: sample stdev ~ r."""
    step = volatility / math.sqrt(252)
    prices, price = [], 100.0
    for index in range(count):
        prices.append(price)
        price *= math.exp(step if index % 2 == 0 else -step)
    return prices


class Reader:
    """Answers each classifier's reference and bar queries from in-memory tables."""

    def __init__(self, fail: str = "") -> None:
        self.fail = fail
        self.queries: list[str] = []
        self.domicile = {AAPL: b"US", TSM: b"TW", SMALLCO: b"\x00\x00"}
        self.exchanges = {"NASDAQ": "Nasdaq Stock Market", "NSE": "National Stock Exchange"}
        self.members = {AAPL: {"sp500", "r3k_iwv"}, SMALLCO: {"r3k_iwv"}}
        # Shares outstanding x last close: AAPL mega, TSM large, TCS mid, SMOL micro.
        self.shares = {AAPL: 15e9, TSM: 0.5e9, TCS: 5e6, SMALLCO: 1e8}
        self.prices = {AAPL: 230.0, TSM: 180.0, TCS: 1000.0, SMALLCO: 2.5}
        # Median dollar volume and sessions.
        self.liquidity = {
            AAPL: (12e9, 20),
            TSM: (900e6, 20),
            TCS: (50e6, 20),
            SMALLCO: (2e6, 20),
            WARRANT: (5e9, 14),  # too little history
        }
        self.series = {
            AAPL: closes(0.15),
            TSM: closes(0.30),
            TCS: closes(0.45),
            SMALLCO: closes(0.80),
            WARRANT: closes(0.30, count=30),  # too little history
        }

    def query(self, sql, parameters=None):
        self.queries.append(sql)
        for source, alias in re.findall(r"toString\((?:\w+\.)?(\w+)\) AS (\w+)", sql):
            if source == alias:
                assert not re.search(r"WHERE[^)]*(?<![\w.])" + alias + r" IN", sql), sql
        parameters = parameters or {}
        for table in (
            "ref.entities",
            "ref.exchanges",
            "universe_membership",
            "shares_outstanding",
            "bars_best",
        ):
            if table in sql and self.fail == table:
                raise RuntimeError("clickhouse down")
        ids = parameters.get("ids", [])
        if "ref.contracts" in sql:
            return [
                {
                    "id": i,
                    "underlying_listing_id": CONTRACTS[i][0],
                    "contract_type": CONTRACTS[i][1],
                }
                for i in ids
                if i in CONTRACTS
            ]
        if "ref.entities" in sql:
            return [{"id": i, "domicile": self.domicile[i]} for i in ids if i in self.domicile]
        if "ref.listings" in sql:
            return [
                {
                    "listing_id": i,
                    "symbol": LISTINGS[i][0],
                    "security_type": LISTINGS[i][1],
                    "exchange_code": LISTINGS[i][2],
                    "listing_mic": LISTINGS[i][3],
                    "listing_country": LISTINGS[i][4],
                }
                for i in ids
                if i in LISTINGS
            ]
        if "ref.exchanges" in sql:
            return [
                {"code": c, "name": self.exchanges[c]}
                for c in parameters["codes"]
                if c in self.exchanges
            ]
        if "universe_membership" in sql:
            return [
                {"id": i, "universe_id": u} for i in ids for u in sorted(self.members.get(i, set()))
            ]
        if "security_sector_history" in sql:
            return [{"id": AAPL, "sector_id": "45", "sector": "Information Technology"}]
        if "shares_outstanding" in sql:
            return [{"id": i, "shares": self.shares[i]} for i in ids if i in self.shares]
        if "bars_best" in sql:
            if "dollar_volume" in sql:
                return [
                    {"id": i, "dollar_volume": v, "sessions": n}
                    for i in ids
                    if i in self.liquidity
                    for v, n in [self.liquidity[i]]
                ]
            if "AS day" in sql:
                # Newest first, as the bars helper orders them.
                return [
                    {"id": i, "day": f"2026-{1 + n // 28:02d}-{1 + n % 28:02d}", "price": p}
                    for i in ids
                    for n, p in reversed(list(enumerate(self.series.get(i, []))))
                ]
            return [{"id": i, "price": self.prices[i]} for i in ids if i in self.prices]
        raise AssertionError(sql)


def labels(dim, rows, reader=None):
    labelled, failed = enrich(reader or Reader(), rows, [dim])
    assert failed == []
    return [r["attributes"][dim]["id"] for r in labelled]


def test_resolve_carries_listing_and_contract_fields():
    found = resolve(Reader(), [row(contract=CALL), row(TCS), row(BOND)])
    option, tcs, bond = found
    assert option.listing_id == AAPL and option.contract_id == CALL
    assert option.contract_type == "call" and option.exchange_code == "NASDAQ"
    assert option.mic == "XNAS" and option.listing_country == "US"
    assert (tcs.mic, tcs.listing_country, tcs.contract_id) == ("XNSE", "IN", None)
    # NUL-padded FixedStrings become empty strings.
    assert (bond.mic, bond.listing_country) == ("", "")


def test_asset_class_uses_the_contract_itself():
    rows = [
        row(AAPL),
        row(SPY),
        row(TSM),
        row(contract=CALL),  # an option on AAPL is an Option, not a Stock
        row(contract=FUT),
        row(contract=ODD),  # a contract of unknown kind is never its underlying's class
        row(BOND),
        row(WARRANT),
        row(product_type="OPT", symbol="XYZ 261218C"),  # unresolved broker option
        row(product_type="FUND"),
        row(product_type="STK", symbol="ZZZ"),
        row(symbol="???"),
    ]
    assert labels("asset_class", rows) == [
        "stock",
        "etf",
        "adr",
        "option",
        "future",
        "other",
        "bond",
        "other",
        "option",
        "fund",
        "stock",
        None,
    ]


def test_exchange_is_named_from_ref_exchanges_and_follows_the_underlying():
    labelled, failed = enrich(
        Reader(), [row(AAPL), row(contract=CALL), row(SMALLCO), row(BOND), row()], ["exchange"]
    )
    assert failed == []
    values = [r["attributes"]["exchange"] for r in labelled]
    assert values[0] == {"id": "NASDAQ", "label": "Nasdaq Stock Market"}
    assert values[1] == values[0]
    # An exchange missing from ref.exchanges keeps its code as the label.
    assert values[2] == {"id": "XOTC", "label": "XOTC"}
    assert values[3] == UNCLASSIFIED and values[4] == UNCLASSIFIED


def test_country_prefers_domicile_then_listing_country():
    labelled, _ = enrich(
        Reader(), [row(TSM), row(SMALLCO), row(TCS), row(BOND), row(contract=FUT)], ["country"]
    )
    values = [r["attributes"]["country"] for r in labelled]
    assert values[0] == {"id": "TW", "label": "Taiwan"}
    assert values[1] == {"id": "US", "label": "United States"}  # empty domicile -> listing
    assert values[2] == {"id": "IN", "label": "India"}  # no issuer row -> listing
    assert values[3] == UNCLASSIFIED  # neither known
    assert values[4]["id"] == "US"  # the future's underlying


def test_index_membership():
    rows = [row(AAPL), row(SMALLCO), row(TCS), row(contract=CALL), row(symbol="ZZZ")]
    assert labels("index", rows) == ["sp500", "r3k_ex_sp500", "none", "sp500", None]


@pytest.mark.parametrize(
    ("value", "bucket"),
    [
        (250e9, "mega"),
        (200e9, "large"),
        (10e9, "large"),
        (9.99e9, "mid"),
        (2e9, "mid"),
        (0.3e9, "small"),
        (0.29e9, "micro"),
        (0.0, "micro"),
    ],
)
def test_market_cap_bucket_edges(value, bucket):
    assert market_cap_bucket(value)["id"] == bucket


def test_market_cap_classifies_shares_times_last_close():
    reader = Reader()
    reader.prices.pop(TCS)  # no recent close -> Unclassified
    rows = [row(AAPL), row(TSM), row(SMALLCO), row(TCS), row(SPY), row(WARRANT), row()]
    assert labels("market_cap", rows, reader) == [
        "mega",  # 15B x 230 = 3.45T
        "large",  # 0.5B x 180 = 90B
        "micro",  # 100M x 2.5 = 250M
        None,  # no recent close
        "etf",  # ETFs are one bucket
        None,  # no shares outstanding
        None,  # unresolved
    ]
    share_queries = [q for q in reader.queries if "shares_outstanding" in q]
    assert share_queries and all("listing_id IN {ids:Array(UUID)}" in q for q in share_queries)


def test_market_cap_mid_bucket_and_fund_product():
    reader = Reader()  # TCS: 5M shares x 1000 = 5B
    assert labels("market_cap", [row(TCS), row(product_type="FUND")], reader) == ["mid", "etf"]


@pytest.mark.parametrize(
    ("value", "bucket"),
    [
        (2e9, "gt1b"),
        (1e9, "100m_1b"),
        (100e6, "100m_1b"),
        (99e6, "10m_100m"),
        (10e6, "10m_100m"),
        (9e6, "lt10m"),
    ],
)
def test_liquidity_bucket_edges(value, bucket):
    assert liquidity_bucket(value)["id"] == bucket


def test_liquidity_needs_fifteen_sessions():
    rows = [row(AAPL), row(TSM), row(TCS), row(SMALLCO), row(WARRANT), row(BOND)]
    assert labels("liquidity", rows) == ["gt1b", "100m_1b", "10m_100m", "lt10m", None, None]


@pytest.mark.parametrize(
    ("value", "bucket"),
    [(0.1, "lt20"), (0.2, "20_35"), (0.35, "35_50"), (0.5, "35_50"), (0.51, "gt50")],
)
def test_volatility_bucket_edges(value, bucket):
    assert volatility_bucket(value)["id"] == bucket


def test_annualised_volatility():
    value = annualised_volatility(closes(0.30))
    assert value is not None and abs(value - 0.30) < 0.01
    assert annualised_volatility([100.0] * 61) == 0.0
    assert annualised_volatility(closes(0.30, count=40)) is None  # 39 returns
    # A non-positive close drops the returns around it.
    broken = closes(0.30)
    broken[30] = 0.0
    assert annualised_volatility(broken) is not None


def test_volatility_classifies_sorted_closes():
    rows = [row(AAPL), row(TSM), row(TCS), row(SMALLCO), row(WARRANT), row(contract=FUT)]
    assert labels("volatility", rows) == ["lt20", "20_35", "35_50", "gt50", None, "lt20"]


@pytest.mark.parametrize(
    ("dim", "table"),
    [
        ("country", "ref.entities"),
        ("exchange", "ref.exchanges"),
        ("index", "universe_membership"),
        ("market_cap", "shares_outstanding"),
        ("liquidity", "bars_best"),
        ("volatility", "bars_best"),
    ],
)
def test_failed_lookup_is_unavailable_not_unclassified(dim, table):
    labelled, failed = enrich(Reader(fail=table), [row(AAPL)], [dim, "asset_class"])
    assert failed == [dim]
    assert set(labelled[0]["attributes"]) == {"asset_class"}


def test_every_query_is_bounded_to_the_requested_listings():
    reader = Reader()
    _, failed = enrich(reader, [row(AAPL), row(contract=CALL), row(TCS)], list(ATTRIBUTES))
    assert failed == []
    bars = [q for q in reader.queries if "bars_best" in q]
    assert len(bars) == 3
    for sql in bars:
        assert "listing_id IN {ids:Array(UUID)}" in sql
        assert "LIMIT" in sql and "BY listing_id" in sql
        days = int(re.search(r"INTERVAL (\d+) DAY", sql).group(1))  # type: ignore[union-attr]
        assert days <= 120
    for sql in reader.queries:
        if "ref.exchanges" not in sql and "ref.identifier_aliases" not in sql:
            assert "{ids:Array(UUID)}" in sql, sql


def test_no_listing_issues_no_classifier_queries():
    reader = Reader()
    labelled, failed = enrich(reader, [row(symbol="ZZZ")], list(ATTRIBUTES))
    assert failed == [] and reader.queries == []
    assert all(value == UNCLASSIFIED for value in labelled[0]["attributes"].values())


def test_recent_daily_bars_sql_is_bounded():
    sql = recent_daily_bars_sql(
        table="market.bars_best", where="listing_id IN x", sessions=20, days=60
    )
    assert "INTERVAL 60 DAY" in sql and "LIMIT 20 BY listing_id" in sql
    assert "resolution = 'daily'" in sql and "AND listing_id IN x" in sql


def test_dimensions_metadata():
    items = {item["id"]: item for item in dimensions()}
    assert set(items) == {
        "asset_class",
        "exchange",
        "sector",
        "country",
        "index",
        "market_cap",
        "liquidity",
        "volatility",
    }
    groups = {"Instrument", "Classification", "Size & style"}
    for item in items.values():
        assert item["group"] in groups
        assert isinstance(item["ordinal"], bool)
        assert item["description"]
        assert item["buckets"][-1] == UNCLASSIFIED
        ids = [bucket["id"] for bucket in item["buckets"]]
        assert len(ids) == len(set(ids))
    assert items["sector"]["group"] == "Classification"
    assert items["asset_class"]["group"] == "Instrument"
    assert {k for k, v in items.items() if v["group"] == "Size & style"} == {
        "market_cap",
        "liquidity",
        "volatility",
    }
    assert {k for k, v in items.items() if v["ordinal"]} == {
        "market_cap",
        "liquidity",
        "volatility",
    }
    assert [b["id"] for b in items["market_cap"]["buckets"]] == [
        "mega",
        "large",
        "mid",
        "small",
        "micro",
        "etf",
        None,
    ]
