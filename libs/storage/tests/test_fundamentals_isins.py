"""``FundamentalsStore.isins_for``: listing -> its security's ISIN (India fundamentals)."""

from __future__ import annotations

from uuid import uuid4

from factorlab.storage.fundamentals_store import FundamentalsStore
from factorlab.testkit.fake_clickhouse import FakeClickHouse


def test_isins_come_from_each_listings_security():
    db = FakeClickHouse()
    tcs, no_isin = uuid4(), uuid4()
    bse, nse, bare, other = uuid4(), uuid4(), uuid4(), uuid4()
    db.insert(
        "ref.securities",
        [(tcs, "INE467B01029"), (no_isin, None)],
        ["security_id", "isin"],
    )
    db.insert(
        "ref.listings",
        [(bse, tcs), (nse, tcs), (bare, no_isin), (other, tcs)],
        ["listing_id", "security_id"],
    )
    store = FundamentalsStore(db)
    # BSE and NSE listings of one company share its ISIN; a security without one is absent,
    # and only the asked listings are returned.
    assert store.isins_for([bse, nse, bare, uuid4()]) == {
        bse: "INE467B01029",
        nse: "INE467B01029",
    }
    assert store.isins_for([]) == {}


def test_fixed_string_isins_are_decoded():
    class Bytes(FakeClickHouse):
        def query(self, sql, parameters=None, column_formats=None):  # pyright: ignore[reportMissingParameterType]
            result = super().query(sql, parameters, column_formats)
            result.result_rows = [(lid, isin.encode()) for lid, isin in result.result_rows]
            return result

    db = Bytes()
    sec, listing = uuid4(), uuid4()
    db.insert("ref.securities", [(sec, "ine467b01029")], ["security_id", "isin"])
    db.insert("ref.listings", [(listing, sec)], ["listing_id", "security_id"])
    assert FundamentalsStore(db).isins_for([listing]) == {listing: "INE467B01029"}


def test_accessions_are_grouped_by_entity():
    db = FakeClickHouse()
    a, b, c = uuid4(), uuid4(), uuid4()
    db.insert(
        "fundamentals.filings",
        [(a, uuid4(), "NSE:X1"), (a, uuid4(), "NSE:X2"), (b, uuid4(), "NSE:Y1")],
        ["entity_id", "filing_id", "accession_number"],
    )
    store = FundamentalsStore(db)
    assert store.accessions_for([a, c]) == {a: {"NSE:X1", "NSE:X2"}}
    assert store.accessions_for([]) == {}
