"""Sink conformance (docs/architecture/07 §13.2).

Every sink implementation must behave identically on these scenarios:
lineage guard, provider-neutral identity (alias -> ISIN -> symbol -> mint),
mint only when allowed, park-don't-drop, and multi-provider rows on one listing.
Each scenario runs against ``InMemorySink`` and ``ClickHouseSinks`` (over a
stateful fake client).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from factorlab.ingest.datasets import (
    BarRecord,
    ConstituentRecord,
    ContractBarRecord,
    ContractQuoteRecord,
    ContractRecord,
    CorporateActionRecord,
    EntityRef,
    InstrumentRecord,
    InstrumentRef,
    SectorRecord,
    ShareholdingRecord,
    SharesOutstandingRecord,
)
from factorlab.ingest.memory import InMemorySink
from factorlab.ingest.provider import RawCapture, ingestion_run
from factorlab.storage.sinks import ClickHouseSinks
from factorlab.storage.v2_india import V2IndiaStorage
from factorlab.testkit.fake_clickhouse import FakeClickHouse

NOW = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)  # 09:30 IST
ISIN = "INE002A01018"


class MemoryHarness:
    name = "memory"

    def __init__(self) -> None:
        self.sink = InMemorySink()

    def listing_count(self) -> int:
        return len(self.sink.listings)

    def bars(self, table: str = "market.bars") -> list[tuple[uuid.UUID, str, str]]:
        return [
            (row.target_id, row.provenance.source, row.provenance.source_channel)
            for row in self.sink.rows.get(table, [])
        ]

    def parked(self) -> int:
        return len(self.sink.unresolved)


class ClickHouseHarness:
    name = "clickhouse"

    def __init__(self) -> None:
        self.client = FakeClickHouse()
        self.sink = ClickHouseSinks(V2IndiaStorage(self.client))

    def listing_count(self) -> int:
        return len(self.client.rows("ref.listings"))

    def bars(self, table: str = "market.bars") -> list[tuple[uuid.UUID, str, str]]:
        key = "listing_id" if table == "market.bars" else "contract_id"
        return [
            (row[key], row["source"], row.get("source_channel", ""))
            for row in self.client.rows(table)
        ]

    def parked(self) -> int:
        return len(self.client.log["meta.unresolved_entities"])


@pytest.fixture(params=[MemoryHarness, ClickHouseHarness], ids=lambda h: h.name)
def harness(request):
    return request.param()


def ref(
    kind: str, value: str, symbol: str = "RELIANCE", isin: str | None = ISIN, exchange: str = "NSE"
) -> InstrumentRef:
    return InstrumentRef(kind, value, exchange, symbol, "IN", isin=isin)


def instrument(r: InstrumentRef) -> InstrumentRecord:
    return InstrumentRecord(
        ref=r,
        name=r.trading_symbol,
        product_type="common",
        currency="INR",
        tick_size=Decimal("0.05"),
    )


def bar(r: InstrumentRef, minute: int = 0, price: str = "100") -> BarRecord:
    value = Decimal(price)
    return BarRecord(
        r, "1min", NOW + timedelta(minutes=minute), value, value, value, value, volume=10
    )


def run(sink, source: str = "upstox"):
    return ingestion_run(sink, pipeline="conformance", source=source, market_code="IND")


def write(sink, method: str, rows, *, source: str = "upstox", channel: str | None = None, **kwargs):
    with run(sink, source) as ctx:
        raw_id = ctx.archive(RawCapture(b"{}", "k", "http", NOW), source_channel=channel or source)
        provenance = ctx.provenance(
            source_channel=channel or f"{source}:test", raw_id=raw_id, as_of_time=NOW
        )
        result = getattr(sink, method)(rows, provenance=provenance, **kwargs)
        ctx.succeed_unit("u", result.rows_written)
    return result


UPSTOX = ref("upstox_instrument_key", "NSE_EQ|INE002A01018")
OTHER = ref("other_symbol", "RELIANCE.NS")


def test_writes_require_the_active_run(harness):
    sink = harness.sink
    with run(sink) as ctx:
        foreign = ctx.provenance(source_channel="upstox:x", raw_id=None, as_of_time=NOW)
    with pytest.raises(RuntimeError):
        sink.upsert_instruments([instrument(UPSTOX)], provenance=foreign)
    with run(sink), pytest.raises(RuntimeError):
        sink.write_bars([bar(UPSTOX)], provenance=foreign)


def test_mint_then_resolve_other_provider_onto_same_listing(harness):
    assert write(harness.sink, "upsert_instruments", [instrument(UPSTOX)]).rows_written == 1
    result = write(
        harness.sink, "upsert_instruments", [instrument(OTHER)], source="other", mode="alias_only"
    )
    assert (result.rows_written, result.unresolved) == (1, 0)
    assert harness.listing_count() == 1


def _only_listing(harness) -> uuid.UUID:
    if isinstance(harness, MemoryHarness):
        return next(iter(harness.sink.listings))
    return harness.client.rows("ref.listings")[0]["listing_id"]


def test_aliases_for_returns_each_providers_own_identifier(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    write(
        harness.sink, "upsert_instruments", [instrument(OTHER)], source="other", mode="alias_only"
    )
    listing = _only_listing(harness)
    assert (
        harness.sink.aliases_for([listing], alias_kind="upstox_instrument_key")[listing].alias_value
        == "NSE_EQ|INE002A01018"
    )
    other = harness.sink.aliases_for([listing], alias_kind="other_symbol")[listing]
    assert (other.alias_value, other.isin, other.exchange_code) == ("RELIANCE.NS", ISIN, "NSE")
    assert harness.sink.aliases_for([uuid.uuid4()], alias_kind="other_symbol") == {}


def test_unknown_instrument_is_parked_when_minting_is_not_allowed(harness):
    result = write(
        harness.sink,
        "upsert_instruments",
        [instrument(ref("other_symbol", "NEWCO.NS", "NEWCO", isin=None))],
        source="other",
        mode="alias_only",
    )
    assert (result.rows_written, result.unresolved) == (0, 1)
    assert harness.listing_count() == 0 and harness.parked() == 1


def test_symbol_fallback_refuses_a_different_isin(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    reused = ref("other_symbol", "RELIANCE.X", isin="INE999A01011")
    result = write(
        harness.sink, "upsert_instruments", [instrument(reused)], source="other", mode="alias_only"
    )
    assert result.unresolved == 1 and harness.listing_count() == 1


def test_symbol_only_ref_resolves_when_unambiguous(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    hint = ref("other_symbol", "RELIANCE", isin=None)
    result = write(harness.sink, "write_bars", [bar(hint)], source="other")
    assert (result.rows_written, result.unresolved) == (1, 0)


def test_two_providers_bars_share_a_listing_and_keep_their_source(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    write(
        harness.sink, "upsert_instruments", [instrument(OTHER)], source="other", mode="alias_only"
    )
    write(
        harness.sink, "write_bars", [bar(UPSTOX, 0), bar(UPSTOX, 1)], channel="upstox:v3_intraday"
    )
    write(harness.sink, "write_bars", [bar(OTHER, 0)], source="other", channel="other:rest")
    rows = harness.bars()
    assert len({target for target, _, _ in rows}) == 1
    assert sorted(source for _, source, _ in rows) == ["other", "upstox", "upstox"]
    listing = rows[0][0]
    marks = harness.sink.watermarks(
        [listing], dataset="market.bars", source="upstox", resolution="1min"
    )
    assert marks[listing] == NOW + timedelta(minutes=1)
    assert (
        harness.sink.watermarks(
            [listing], dataset="market.bars", source="other", resolution="1min"
        )[listing]
        == NOW
    )


def test_unresolved_bars_are_parked_not_written(harness):
    result = write(harness.sink, "write_bars", [bar(UPSTOX)])
    assert (result.rows_written, result.unresolved) == (0, 1)
    assert harness.bars() == [] and harness.parked() == 1


def test_contracts_resolve_underlying_and_contract_bars_resolve_by_alias(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    future = ref("upstox_instrument_key", "NSE_FO|66691", "RELIANCE FUT 29 SEP 26", isin=None)
    contract = ContractRecord(
        ref=future,
        underlying=UPSTOX,
        product_type="single_stock_future",
        expiry=date(2026, 9, 29),
        lot_size=500,
        tick_size=Decimal("0.1"),
    )
    orphan = ContractRecord(
        ref=ref("upstox_instrument_key", "NSE_FO|1", "GHOST FUT", isin=None),
        underlying=ref(
            "upstox_instrument_key", "NSE_EQ|INE000000000", "GHOST", isin="INE000000000"
        ),
        product_type="single_stock_future",
        expiry=date(2026, 9, 29),
    )
    result = write(harness.sink, "upsert_contracts", [contract, orphan])
    assert (result.rows_written, result.unresolved) == (1, 1)
    value = Decimal(101)
    bars = write(
        harness.sink,
        "write_contract_bars",
        [ContractBarRecord(future, "1min", NOW, value, value, value, value, volume=5, oi=7)],
    )
    assert bars.rows_written == 1
    assert len(harness.bars("market.futures_contract_bars")) == 1


def test_clickhouse_bar_rows_carry_provenance_and_market_calendar():
    harness = ClickHouseHarness()
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    write(
        harness.sink, "write_bars", [bar(UPSTOX, -30), bar(UPSTOX, 0)], channel="upstox:v3_intraday"
    )
    first, second = harness.client.rows("market.bars")
    assert (first["session"], second["session"]) == ("pre", "regular")  # 09:00 / 09:30 IST
    assert second["trade_date"] == date(2026, 9, 24)
    assert second["source_channel"] == "upstox:v3_intraday"
    assert second["raw_id"] is not None and second["as_of_time"] == NOW
    assert second["product_type"] == "common" and second["country_code"] == "IN"
    alias = harness.client.rows("ref.identifier_aliases")[0]
    assert (alias["source"], alias["confidence"]) == ("upstox", "exact")


def test_clickhouse_resolution_confidence_is_recorded_on_new_aliases():
    harness = ClickHouseHarness()
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    write(
        harness.sink, "upsert_instruments", [instrument(OTHER)], source="other", mode="alias_only"
    )
    by_kind = {a["alias_kind"]: a for a in harness.client.rows("ref.identifier_aliases")}
    assert by_kind["other_symbol"]["confidence"] == "high"  # matched on ISIN + exchange
    assert by_kind["other_symbol"]["source"] == "other"


def test_clickhouse_rewrites_are_idempotent_with_rising_versions():
    harness = ClickHouseHarness()
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    write(harness.sink, "write_bars", [bar(UPSTOX)])
    write(harness.sink, "write_bars", [bar(UPSTOX)])
    versions = [row["version"] for row in harness.client.log["market.bars"]]
    assert len(versions) == 2 and versions[1] > versions[0]
    keys = {
        (r["listing_id"], r["bar_time"], r["source"]) for r in harness.client.log["market.bars"]
    }
    assert len(keys) == 1


def test_mic_resolves_to_existing_exchange_code_without_reminting():
    db = FakeClickHouse(exchanges={"NASDAQ": ("XNAS", "US", "USD")})
    sink = ClickHouseSinks(V2IndiaStorage(db))
    native = InstrumentRef("first_symbol", "ALPHA", "NASDAQ", "ALPHA", "US")
    mic = InstrumentRef("second_symbol", "ALPHA", "XNAS", "ALPHA", "US")
    initial = InstrumentRecord(native, "Alpha", "common", "USD")
    alternate = InstrumentRecord(mic, "Alpha", "common", "USD")
    assert write(sink, "upsert_instruments", [initial], source="first").rows_written == 1
    [before] = db.rows("ref.listings")
    assert write(sink, "upsert_instruments", [alternate], source="second").rows_written == 1
    [after] = db.rows("ref.listings")
    assert after["listing_id"] == before["listing_id"]
    assert after["exchange_code"] == "NASDAQ"
    assert {r["target_id"] for r in db.rows("ref.identifier_aliases")} == {before["listing_id"]}


def test_clickhouse_raw_archive_round_trips_for_replay(monkeypatch):
    harness = ClickHouseHarness()
    original_query = harness.client.query

    def query(sql, parameters=None, column_formats=None):
        result = original_query(sql, parameters=parameters, column_formats=column_formats)
        if "FROM raw.archive" in sql and (column_formats or {}).get("response_body") != "bytes":
            # Native String decoding renders non-UTF8 gzip bytes as hex text.
            result.result_rows = [
                tuple(
                    value.hex() if index == 7 and isinstance(value, bytes) else value
                    for index, value in enumerate(row)
                )
                for row in result.result_rows
            ]
        return result

    monkeypatch.setattr(harness.client, "query", query)
    with run(harness.sink) as ctx:
        raw_id = ctx.archive(
            RawCapture(b"\x00payload\xff", "req", "http", NOW, metadata={"k": "v"}),
            source_channel="upstox:v3",
        )
    archived = harness.sink.load_raw(raw_id)
    assert (archived.source, archived.source_channel) == ("upstox", "upstox:v3")
    assert archived.capture.body == b"\x00payload\xff"
    assert archived.capture.metadata == {"k": "v"}
    with pytest.raises(KeyError):
        harness.sink.load_raw(uuid.uuid4())


def test_existing_legacy_listing_is_found_by_alias_and_never_rekeyed():
    """A listing written by today's Upstox path keeps its id when the new path writes to it."""
    harness = ClickHouseHarness()
    storage = harness.sink.storage
    handle = storage.start_ingestion_run(pipeline="legacy", source="upstox")
    _, _, legacy = storage.references.upsert_listing(
        {
            "instrument_key": "NSE_EQ|INE002A01018",
            "isin": ISIN,
            "country_code": "IN",
            "exchange_code": "NSE",
            "currency_code": "INR",
            "trading_symbol": "RELIANCE",
            "name": "Reliance",
            "security_type": "common",
        },
        alias_kind="upstox_instrument_key",
        alias_value="NSE_EQ|INE002A01018",
        source="upstox",
    )
    storage.finish_ingestion_run(handle, status="success")
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    assert [row["listing_id"] for row in harness.client.rows("ref.listings")] == [legacy]


def test_resolve_only_writes_nothing_but_reports_resolution(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    newco = ref("other_symbol", "NEWCO.NS", "NEWCO", isin=None)
    result = write(
        harness.sink,
        "upsert_instruments",
        [instrument(OTHER), instrument(newco)],
        source="other:shadow",
        mode="resolve_only",
    )
    assert (result.rows_written, result.resolved, result.unresolved) == (0, 1, 1)
    listing = _only_listing(harness)
    assert harness.sink.aliases_for([listing], alias_kind="other_symbol") == {}


def test_alias_only_never_overwrites_attributes():
    harness = ClickHouseHarness()
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    renamed = InstrumentRecord(ref=OTHER, name="Something Else", product_type="etf", currency="INR")
    write(harness.sink, "upsert_instruments", [renamed], source="other", mode="alias_only")
    [listing] = harness.client.rows("ref.listings")
    [security] = harness.client.rows("ref.securities")
    assert listing["trading_symbol"] == "RELIANCE" and security["security_type"] == "common"
    assert len(harness.client.log["ref.listings"]) == 1  # never rewritten


def test_unknown_reference_mode_is_rejected(harness):
    if isinstance(harness, MemoryHarness):
        pytest.skip("the in-memory sink trusts the engine's mode")
    with pytest.raises(ValueError):
        write(harness.sink, "upsert_instruments", [instrument(UPSTOX)], mode="yolo")


def test_clickhouse_period_bars_are_keyed_at_exchange_local_midnight():
    client = FakeClickHouse()
    sink = ClickHouseSinks(V2IndiaStorage(client))
    aapl = InstrumentRef("eodhd_symbol", "AAPL.US", "XNAS", "AAPL", "US", isin="US0378331005")
    write(
        sink,
        "upsert_instruments",
        [InstrumentRecord(ref=aapl, name="Apple", product_type="common", currency="USD")],
        source="eodhd",
    )
    value = Decimal(230)
    # Schwab-style stamp (05:00Z) and EODHD-style date-at-midnight-NY both key to 04:00Z.
    for stamp in (datetime(2026, 9, 23, 5, 0, tzinfo=UTC), datetime(2026, 9, 23, 4, 0, tzinfo=UTC)):
        write(
            sink,
            "write_bars",
            [BarRecord(aapl, "daily", stamp, value, value, value, value, volume=1)],
            source="eodhd",
        )
    rows = client.log["market.bars"]
    assert {r["bar_time"] for r in rows} == {datetime(2026, 9, 23, 4, 0, tzinfo=UTC)}
    assert {r["trade_date"] for r in rows} == {date(2026, 9, 23)}
    assert {r["session"] for r in rows} == {"regular"}


def _member(r: InstrumentRef, code: str = "nifty5") -> ConstituentRecord:
    return ConstituentRecord(code, r, universe_name="Test Five")


def _seed_universe_listings(harness) -> list[InstrumentRef]:
    refs = [
        ref("upstox_instrument_key", f"NSE_EQ|INE00000{i}01{i}", f"SYM{i}", isin=None)
        for i in range(6)
    ]
    write(harness.sink, "upsert_instruments", [instrument(r) for r in refs])
    return refs


def _write_members(harness, members, *, day, mode="authoritative"):
    with run(harness.sink, "github_csv") as ctx:
        provenance = ctx.provenance(
            source_channel="github_csv:csv",
            raw_id=None,
            as_of_time=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
        )
        result = harness.sink.write_constituents(members, provenance=provenance, mode=mode)
        ctx.succeed_unit("u", result.rows_written)
    return result


def test_universe_snapshots_become_effective_dated_membership(harness):
    refs = _seed_universe_listings(harness)
    bare = [InstrumentRef("", "", "", r.trading_symbol, "IN") for r in refs]  # tickers only
    day1, day2 = date(2026, 9, 1), date(2026, 9, 24)
    first = _write_members(harness, [_member(r) for r in bare[:5]], day=day1)
    assert (first.rows_written, first.resolved, first.unresolved) == (5, 5, 0)
    ids1 = harness.sink.universe_members(["nifty5"], as_of=day1)
    assert len(ids1) == 5
    second = _write_members(harness, [_member(r) for r in [*bare[1:5], bare[5]]], day=day2)
    assert second.rows_written == 2  # one opened, one closed
    now_members = set(harness.sink.universe_members(["nifty5"], as_of=day2))
    before = set(harness.sink.universe_members(["nifty5"], as_of=date(2026, 9, 23)))
    assert len(now_members) == 5 and now_members != before and before == set(ids1)
    assert harness.sink.universe_members(["nifty5"], as_of=date(2026, 8, 31)) == []


def test_universe_snapshot_guard_and_non_primary_modes(harness):
    refs = _seed_universe_listings(harness)
    _write_members(harness, [_member(r) for r in refs[:5]], day=date(2026, 9, 1))
    with pytest.raises(ValueError):
        _write_members(harness, [_member(refs[0])], day=date(2026, 9, 2))  # drops 4 of 5
    shadow = _write_members(
        harness, [_member(r) for r in refs[1:]], day=date(2026, 9, 3), mode="resolve_only"
    )
    assert (shadow.rows_written, shadow.resolved) == (0, 5)
    assert len(harness.sink.universe_members(["nifty5"], as_of=date(2026, 9, 3))) == 5
    ghost = _member(InstrumentRef("", "", "", "GHOST", "IN"))
    parked = _write_members(harness, [*(_member(r) for r in refs[:5]), ghost], day=date(2026, 9, 4))
    assert (parked.rows_written, parked.unresolved) == (0, 1)


def test_active_listings_by_exchange(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    assert harness.sink.active_listings("NSE") == [_only_listing(harness)]
    assert harness.sink.active_listings("BSE") == []


def test_long_history_insert_stays_within_monthly_partition_limit():
    harness = ClickHouseHarness()
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    rows = [
        BarRecord(
            UPSTOX,
            "daily",
            datetime(year, month, 2, tzinfo=UTC),
            Decimal(10),
            Decimal(12),
            Decimal(9),
            Decimal(11),
            volume=100,
        )
        for year in range(1985, 2027)
        for month in range(1, 13)
    ]
    from unittest.mock import Mock

    insert = Mock(wraps=harness.client.insert)
    harness.client.insert = insert
    write(harness.sink, "write_bars", rows)
    blocks = [c for c in insert.call_args_list if c.args[0] == "market.bars"]
    assert len(blocks) == 9
    assert sum(len(c.args[1]) for c in blocks) == len(rows)
    for call in blocks:
        columns = call.kwargs["column_names"]
        i = columns.index("trade_date")
        assert len({(row[i].year, row[i].month) for row in call.args[1]}) <= 60


def test_unresolved_snapshot_preserves_every_existing_membership(harness):
    refs = [
        ref("upstox_instrument_key", f"NSE_EQ|TEST{i}", symbol=f"TEST{i}", isin=None)
        for i in range(5)
    ]
    write(harness.sink, "upsert_instruments", [instrument(r) for r in refs])
    write(harness.sink, "write_constituents", [ConstituentRecord("test", r) for r in refs])
    before = set(harness.sink.universe_members(["test"]))
    missing = ref("upstox_instrument_key", "NSE_EQ|MISSING", symbol="MISSING", isin=None)
    result = write(
        harness.sink,
        "write_constituents",
        [ConstituentRecord("test", r) for r in [*refs[:4], missing]],
    )
    assert result.unresolved == 1 and result.rows_written == 0
    assert len(before) == 5 and set(harness.sink.universe_members(["test"])) == before


# -- ref.security_sectors / fundamentals.shares_outstanding ----------------------------
def _open_sectors(harness) -> dict[uuid.UUID, str]:
    if isinstance(harness, MemoryHarness):
        return {
            lid: spans[-1][0]
            for lid, spans in harness.sink.sector_history.get("gics", {}).items()
            if spans[-1][2] is None
        }
    return {
        h["listing_id"]: h["sector_id"]
        for h in harness.client.rows("ref.security_sector_history")
        if h["effective_to"] is None
    }


def _write_sectors(harness, rows, *, day, mode="authoritative"):
    with run(harness.sink, "ishares") as ctx:
        provenance = ctx.provenance(
            source_channel="ishares:holdings",
            raw_id=None,
            as_of_time=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
        )
        result = harness.sink.write_sectors(rows, provenance=provenance, mode=mode)
        ctx.succeed_unit("u", result.rows_written)
    return result


def test_sector_snapshots_become_effective_dated_assignments(harness):
    refs = _seed_universe_listings(harness)
    bare = [InstrumentRef("", "", "", r.trading_symbol, "IN") for r in refs]
    sectors = ["45", "45", "40", "40", "10", "35"]
    first = _write_sectors(
        harness,
        [SectorRecord(r, s, "Sector " + s) for r, s in zip(bare, sectors, strict=True)],
        day=date(2026, 9, 1),
    )
    assert (first.rows_written, first.resolved, first.unresolved) == (6, 6, 0)
    moved = [*sectors[:5], "50"]  # one listing reclassified
    second = _write_sectors(
        harness,
        [SectorRecord(r, s) for r, s in zip(bare, moved, strict=True)],
        day=date(2026, 9, 24),
    )
    assert second.rows_written == 2  # old row closed, new row opened
    assert sorted(_open_sectors(harness).values()) == sorted(moved)
    shadow = _write_sectors(
        harness, [SectorRecord(bare[0], "60")], day=date(2026, 9, 25), mode="resolve_only"
    )
    assert (shadow.rows_written, shadow.resolved) == (0, 1)
    with pytest.raises(ValueError):  # five of six assignments vanish
        _write_sectors(harness, [SectorRecord(bare[0], "45")], day=date(2026, 9, 26))


def test_unresolved_sector_tickers_are_parked(harness):
    refs = _seed_universe_listings(harness)
    bare = [InstrumentRef("", "", "", r.trading_symbol, "IN") for r in refs]
    ghost = InstrumentRef("", "", "", "GHOST", "IN")
    result = _write_sectors(
        harness, [SectorRecord(r, "45") for r in [*bare, ghost]], day=date(2026, 9, 1)
    )
    assert (result.rows_written, result.unresolved) == (6, 1)
    assert harness.parked() == 1


def test_shares_outstanding_are_facts_on_the_listing(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    rows = [SharesOutstandingRecord(UPSTOX, date(2026, 9, 24), 13_532_472_634, Decimal("1.9e13"))]
    ghost = ref("upstox_instrument_key", "NSE_EQ|GHOST", symbol="GHOST", isin=None)
    result = write(
        harness.sink,
        "write_shares_outstanding",
        [*rows, SharesOutstandingRecord(ghost, date(2026, 9, 24), 5)],
    )
    assert (result.rows_written, result.unresolved) == (1, 1)


def _table(harness, table: str) -> int:
    if isinstance(harness, MemoryHarness):
        return len(harness.sink.rows.get(table, []))
    return len(harness.client.rows(table))


def test_shareholding_resolves_the_issuer_and_a_refetch_replaces(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    issuer = EntityRef("isin", ISIN, "issuer")
    hint = InstrumentRef("", "", "NSE", "RELIANCE", "IN", isin=ISIN)
    seen = datetime(2026, 10, 21, 10, 55, tzinfo=UTC)
    rows = [
        ShareholdingRecord(
            issuer, date(2026, 9, 30), "promoter", seen, Decimal("50.44"), issuer_hint=hint
        ),
        ShareholdingRecord(
            issuer, date(2026, 9, 30), "public", seen, Decimal("49.56"), issuer_hint=hint
        ),
    ]
    ghost = ShareholdingRecord(
        EntityRef("isin", "INE000000000", "issuer"), date(2026, 9, 30), "public", seen
    )
    result = write(harness.sink, "write_shareholding", [*rows, ghost], source="nse")
    assert (result.rows_written, result.unresolved) == (2, 1)
    write(harness.sink, "write_shareholding", rows, source="nse")
    if isinstance(harness, ClickHouseHarness):  # the store keeps one row per key
        assert _table(harness, "fundamentals.shareholding_patterns") == 2


def test_corporate_actions_resolve_the_security_by_isin(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    security = InstrumentRef("", "", "NSE", "RELIANCE", "IN", isin=ISIN)
    bonus = CorporateActionRecord(
        security, "bonus:2024-10-28", "split", date(2024, 10, 28), NOW, split_from=2, split_to=1
    )
    dividend = CorporateActionRecord(
        security,
        "dividend:2026-06-05",
        "dividend",
        date(2026, 6, 5),
        NOW,
        cash_amount=Decimal(6),
        currency="INR",
    )
    ghost = InstrumentRef("", "", "NSE", "GHOST", "IN", isin="INE000000000")
    stray = CorporateActionRecord(
        ghost, "x", "dividend", date(2026, 1, 1), NOW, cash_amount=Decimal(1)
    )
    result = write(harness.sink, "write_corporate_actions", [bonus, dividend, stray], source="nse")
    assert (result.rows_written, result.unresolved) == (2, 1)
    write(harness.sink, "write_corporate_actions", [bonus, dividend], source="nse")
    if isinstance(harness, ClickHouseHarness):
        stored = harness.client.rows("ref.corporate_actions")
        assert len(stored) == 2
        assert {(r["action_type"], r["split_from"], r["split_to"]) for r in stored} == {
            ("split", 2, 1),
            ("dividend", None, None),
        }


class USFuturesClickHouseHarness(ClickHouseHarness):
    def __init__(self) -> None:
        self.client = FakeClickHouse({"XCME": ("XCME", "US", "USD")})
        self.sink = ClickHouseSinks(V2IndiaStorage(self.client))


@pytest.fixture(params=[MemoryHarness, USFuturesClickHouseHarness], ids=lambda h: h.name)
def us_futures(request):
    return request.param()


def test_futures_root_contract_and_quotes_resolve_by_schwab_alias(us_futures):
    sink = us_futures.sink
    root = InstrumentRef("schwab_symbol", "/ES", "XCME", "/ES", "US")
    future = InstrumentRef("schwab_symbol", "/ESZ26", "XCME", "/ESZ26", "US")
    write(
        sink,
        "upsert_instruments",
        [InstrumentRecord(root, "E-mini S&P 500", "index_future", "USD")],
        source="schwab",
    )
    contract = ContractRecord(
        ref=future,
        underlying=root,
        product_type="index_future",
        expiry=date(2026, 12, 18),
        multiplier=50,
        tick_size=Decimal("0.25"),
    )
    assert write(sink, "upsert_contracts", [contract], source="schwab").rows_written == 1
    observed = datetime(2026, 10, 19, 23, 0, tzinfo=UTC)  # 19:00 New York, Monday
    quote = ContractQuoteRecord(
        future,
        observed,
        last_price=Decimal("5800.25"),
        bid=Decimal(5800),
        ask=Decimal("5800.5"),
        day_volume=1200,
        oi=2_000_000,
        settlement_price=Decimal("5790.75"),
    )
    ghost = ContractQuoteRecord(
        InstrumentRef("schwab_symbol", "/ESH27", "XCME", "/ESH27", "US"), observed
    )
    result = write(sink, "write_contract_quotes", [quote, ghost], source="schwab")
    assert (result.rows_written, result.unresolved) == (1, 1)
    write(sink, "write_contract_quotes", [quote], source="schwab")  # re-polled, same quote time
    assert len({target for target, _, _ in us_futures.bars("market.futures_quotes")}) == 1


def test_clickhouse_futures_quotes_carry_the_globex_trade_date():
    harness = USFuturesClickHouseHarness()
    test_futures_root_contract_and_quotes_resolve_by_schwab_alias(harness)
    [row] = harness.client.rows("market.futures_quotes")  # FINAL: the re-poll collapsed
    assert row["trade_date"] == date(2026, 10, 20)  # an evening quote trades the next day
    assert row["source_symbol"] == "/ESZ26" and row["settlement_price"] == Decimal("5790.75")
    assert row["raw_id"] is not None and row["source"] == "schwab"


def test_link_instruments_links_existing_mints_new_and_parks_ambiguous(harness):
    write(harness.sink, "upsert_instruments", [instrument(UPSTOX)])
    known = ref("broker_id", "1", isin=ISIN)  # same ISIN: linked, never re-minted
    fresh = ref("broker_id", "2", symbol="NEWCO", isin="INE111A01011")  # nothing matches: minted
    reused = ref("broker_id", "3", isin="INE999A01011")  # ticker taken by another ISIN: parked
    rows = [instrument(known), instrument(fresh), instrument(reused)]
    result = write(harness.sink, "link_instruments", rows, source="broker")
    assert (result.rows_written, result.unresolved, result.resolved) == (2, 1, 1)
    assert harness.listing_count() == 2 and harness.parked() == 1
    # Linked and minted instruments now resolve by their broker alias; a rerun adds nothing.
    again = write(harness.sink, "link_instruments", rows, source="broker")
    assert (again.rows_written, again.unresolved, again.resolved) == (0, 1, 2)
    assert harness.listing_count() == 2
    hint = ref("broker_id", "1", symbol="", isin=None)
    assert write(harness.sink, "write_bars", [bar(hint)], source="broker").unresolved == 0
