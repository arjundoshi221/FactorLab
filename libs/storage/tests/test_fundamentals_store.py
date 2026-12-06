"""FundamentalsStore / ClickHouseFundamentalsReader / ClickHouseCoverageReader (F-052).

A stub client answers the store's own SQL from in-memory rows, so the test pins the row
layout (keys that keep versions and bases apart) and the point-in-time read path.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from factorlab.fundamentals import CoveragePolicy, UsGaapMapper, standardize_history
from factorlab.storage import fundamentals_store as fs

ENTITY = UUID("00000000-0000-0000-0000-0000000000e1")
F1, F2, F3 = (UUID(f"00000000-0000-0000-0000-00000000000{i}") for i in (1, 2, 3))


def at(y, m, d):
    return datetime(y, m, d, 21, tzinfo=UTC)


@dataclass
class Result:
    result_rows: list


class Client:
    def __init__(self, reported=(), holdings=(), watchlist=(), universe=()):
        self.reported = list(reported)
        self.holdings, self.watchlist, self.universe = (
            list(holdings),
            list(watchlist),
            list(universe),
        )
        self.inserted: dict[str, list[dict]] = {}

    def insert(self, table, data, column_names):
        self.inserted.setdefault(table, []).extend(
            dict(zip(column_names, row, strict=True)) for row in data
        )

    def query(self, sql, parameters=None):
        p = parameters or {}
        std = self.inserted.get("fundamentals.line_items", [])
        if sql == fs.REPORTED_SQL:
            return Result(self.reported)
        if sql == fs.LAST_STANDARDIZED_SQL:
            mine = [r["as_of_time"] for r in std if r["entity_id"] == p["entity"]]
            return Result([(max(mine) if mine else datetime(1970, 1, 1),)])
        if sql == fs.STANDARDIZED_SQL:
            return Result(
                [
                    (
                        r["filing_id"],
                        r["tag"],
                        r["statement"],
                        r["period_start"],
                        r["period_end"],
                        r["value"],
                        (r["currency_code"] or "").encode(),  # FixedString(3) -> bytes
                        r["context_ref"],
                        r["dimensions"],
                        r["as_of_time"],
                    )
                    for r in std
                    if json.loads(r["dimensions"])["basis"] == p["basis"]
                    and json.loads(r["dimensions"])["mapping"] == p["mapping"]
                    and r["as_of_time"] <= p["as_of"]
                ]
            )
        if sql == fs.HOLDINGS_SQL:
            return Result(self.holdings)
        if sql == fs.WATCHLIST_SQL:
            return Result(self.watchlist)
        if sql == fs.UNIVERSE_SQL:
            return Result(self.universe)
        raise AssertionError(f"unexpected query: {sql}")


S, Q1, Q2, Q3, Q4 = (
    date(2024, 10, 1),
    date(2024, 12, 31),
    date(2025, 3, 31),
    date(2025, 6, 30),
    date(2025, 9, 30),
)
REPORTED = [
    (F1, at(2025, 2, 1), "us-gaap:Revenues", S, Q1, Decimal(100), "USD"),
    (F1, at(2025, 2, 1), "us-gaap:Revenues", date(2025, 1, 1), Q2, Decimal(110), "USD"),
    (F1, at(2025, 2, 1), "us-gaap:Revenues", S, Q2, Decimal(210), "USD"),
    (F1, at(2025, 2, 1), "us-gaap:Revenues", S, Q3, Decimal(330), "USD"),
    (F2, at(2025, 11, 15), "us-gaap:Revenues", S, Q4, Decimal(460), "USD"),
    (F3, at(2026, 1, 10), "us-gaap:Revenues", S, Q4, Decimal(470), "USD"),
    (F2, at(2025, 11, 15), "us-gaap:Assets", None, Q4, Decimal(5000), "USD"),
    (F2, at(2025, 11, 15), "us-gaap:Something", None, Q4, Decimal(1), ""),  # no unit: dropped
]


def value(frame, metric, end):
    found = frame.get(metric, end)
    assert found is not None, (metric, end)
    return found


def standardize(client):
    store = fs.FundamentalsStore(client)
    facts = store.reported_facts(ENTITY)
    history = standardize_history(facts, UsGaapMapper(), emit_after=store.last_standardized(ENTITY))
    return store, facts, store.write_standardized(ENTITY, history)


def test_reported_facts_carry_acceptance_time_and_unit():
    facts = fs.FundamentalsStore(Client(REPORTED)).reported_facts(ENTITY)
    assert len(facts) == 7
    assert {f.unit for f in facts} == {"USD"}
    assert facts[0].entity == str(ENTITY) and facts[0].filing == str(F1)


def test_rows_keep_versions_and_bases_apart():
    client = Client(REPORTED)
    _, _, written = standardize(client)
    rows = client.inserted["fundamentals.line_items"]
    assert written == len(rows) > 0
    assert {r["tag_standard"] for r in rows} == {fs.STANDARD}
    keys = [
        (
            r["entity_id"],
            r["tag"],
            r["period_end"],
            r["period_start"],
            r["filing_id"],
            r["dimensions"],
        )
        for r in rows
    ]
    assert len(keys) == len(set(keys)), "two values would collapse in the ReplacingMergeTree"
    annual = next(
        r
        for r in rows
        if r["tag"] == "revenue" and json.loads(r["dimensions"])["basis"] == "annual"
    )
    assert annual["unit"] == "currency" and annual["currency_code"] == "USD"
    assert json.loads(annual["context_ref"])["fy"] == 2025
    assert annual["period_type"] == "duration"


def test_reader_is_point_in_time_through_clickhouse_rows():
    client = Client(REPORTED)
    standardize(client)
    reader = fs.ClickHouseFundamentalsReader(client)
    before = reader.history(str(ENTITY), basis="quarter", as_of=at(2025, 12, 31))
    after = reader.history(str(ENTITY), basis="quarter", as_of=at(2026, 2, 1))
    assert value(before, "revenue", Q4).value == 130
    assert value(after, "revenue", Q4).value == 140
    assert value(after, "revenue", Q4).method == "fy_minus_9m"
    assert [v.value for v in after.series("revenue")] == [100, 110, 120, 140]
    instant = reader.history(
        str(ENTITY), basis="instant", as_of=at(2026, 2, 1), metrics=["total_assets"]
    )
    assert value(instant, "total_assets", Q4).value == 5000


def test_rerun_emits_only_new_knowledge():
    client = Client(REPORTED[:5])
    standardize(client)
    first = len(client.inserted["fundamentals.line_items"])
    client.reported = REPORTED
    store, _, written = standardize(client)
    assert written > 0
    new = client.inserted["fundamentals.line_items"][first:]
    # The first run already knew everything up to the 10-K; only the 10-K/A is new.
    assert {r["as_of_time"] for r in new} == {at(2026, 1, 10)}
    assert store.last_standardized(ENTITY) == at(2026, 1, 10)


def test_last_standardized_is_none_before_the_first_run():
    assert fs.FundamentalsStore(Client()).last_standardized(ENTITY) is None


def test_coverage_merges_reasons_per_listing():
    a, b, c = (str(uuid4()) for _ in range(3))
    # country_code is FixedString(2): clickhouse-connect returns bytes.
    client = Client(
        holdings=[(UUID(a), ENTITY, "AAPL", b"US")],
        watchlist=[(UUID(a), None, "AAPL", b"US"), (UUID(b), None, "MSFT", "US")],
        universe=[(UUID(c), None, "NVDA", b"US")],
    )
    reader = fs.ClickHouseCoverageReader(client)
    members = reader.members(CoveragePolicy(("holding", "watchlist")))
    assert [(m.symbol, m.reasons, m.entity_id) for m in members] == [
        ("AAPL", ("holding", "watchlist"), str(ENTITY)),
        ("MSFT", ("watchlist",), None),
    ]
    assert {m.country_code for m in members} == {"US"}
    wide = reader.members(CoveragePolicy(("watchlist", "universe:sp100")))
    assert [m.symbol for m in wide] == ["AAPL", "MSFT", "NVDA"]


def test_coverage_policy_rejects_unknown_reasons():
    with pytest.raises(ValueError, match="unknown coverage reasons"):
        CoveragePolicy(("holdings",))
    assert CoveragePolicy.from_yaml("reasons: [holding, universe:sp100]").universes == ("sp100",)


def test_shipped_coverage_config_parses():
    from factorlab.core.paths import config_dir

    policy = CoveragePolicy.from_yaml(
        (config_dir() / "research" / "coverage.yaml").read_text(encoding="utf-8")
    )
    assert policy.reasons == ("holding", "watchlist")


def test_stored_unit_vocabulary():
    assert fs.stored_unit("per_share", "USD") == "usd_per_share"
    assert fs.stored_unit("per_share", "EUR") == "currency_per_share"
    assert fs.stored_unit("shares", None) == "shares"


class CoverageClient:
    def __init__(self, held=0):
        self.rows: list[dict] = []
        self.held = held

    def insert(self, table, data, column_names):
        assert table == "research.coverage"
        self.rows.extend(dict(zip(column_names, row, strict=True)) for row in data)

    def query(self, sql, parameters=None):
        if sql == fs.HELD_SQL:
            return Result([(self.held,)])
        assert sql == fs.WATCHLIST_ROW_SQL and parameters is not None
        mine = [r for r in self.rows if r["listing_id"] == parameters["listing"]]
        if not mine:
            return Result([])
        r = max(mine, key=lambda r: r["version"])
        return Result([(r["active"], r["note"], r["added_by"], r["added_at"], r["updated_at"])])


def test_watchlist_add_remove_keeps_first_added_at():
    client = CoverageClient(held=1)
    store = fs.CoverageStore(client)
    listing = uuid4()
    assert store.watchlist_entry(listing) is None
    added = store.set_watchlist(listing, entity_id=ENTITY, active=True, note="thesis")
    assert added["active"] and added["note"] == "thesis"
    removed = store.set_watchlist(listing, entity_id=ENTITY, active=False)
    assert not removed["active"]
    assert removed["added_at"] == added["added_at"] and removed["note"] == "thesis"
    assert client.rows[-1]["version"] > client.rows[0]["version"]
    assert client.rows[-1]["reason"] == "watchlist"
    assert store.is_held(listing)
