"""EDGAR 8-K Item 2.02 releases -> fundamentals.earnings_events (F-053)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from typing import ClassVar

from factorlab.ingest.bindings import Binding
from factorlab.ingest.datasets import InstrumentRecord, InstrumentRef
from factorlab.ingest.datasets.fundamentals import CompanyRef, CompanyRequest
from factorlab.ingest.engine import run_binding
from factorlab.ingest.provider import RawCapture, ingestion_run
from factorlab.sources.edgar.earnings_source import EdgarEarningsReleases, session_of
from factorlab.sources.edgar.fundamentals_source import EdgarSettings
from factorlab.storage.sinks import ClickHouseSinks
from factorlab.storage.v2_us import V2USStorage
from factorlab.testkit.fake_clickhouse import FakeClickHouse

NOW = datetime(2026, 12, 7, 3, 30, tzinfo=UTC)
BINDING = Binding(
    dataset="fundamentals.earnings_events", market="USA", provider="edgar", role="secondary"
)


def _submissions(*filings):
    columns = ("accessionNumber", "form", "items", "acceptanceDateTime")
    recent = {name: [f[i] for f in filings] for i, name in enumerate(columns)}
    return json.dumps({"name": "Apple Inc.", "filings": {"recent": recent}}).encode()


def _capture(body):
    return RawCapture(
        body=body,
        request_key="submissions:0000320193",
        transport="http",
        fetched_at=NOW,
        metadata={"cik": "0000320193", "ticker": "AAPL", "country": "US"},
    )


def _source(body=b"{}"):
    class Session:
        def get(self, url, headers=None, timeout=None):
            class Response:
                content, status_code = body, 200
                headers: ClassVar = {"Content-Type": "application/json"}

            return Response()

    return EdgarEarningsReleases(
        EdgarSettings(),
        session=Session(),  # pyright: ignore[reportArgumentType]
        clock=lambda: NOW,
        secret=lambda *_: "UA x@y.z",
    )


def test_only_original_item_202_eight_ks_are_releases():
    body = _submissions(
        ("a-1", "8-K", "2.02,9.01", "2026-10-30T20:30:00.000Z"),  # 16:30 ET
        ("a-2", "8-K", "5.02", "2026-10-01T12:00:00.000Z"),  # not results
        ("a-3", "8-K/A", "2.02", "2026-10-31T12:00:00.000Z"),  # a correction
        ("a-4", "10-Q", "", "2026-10-31T10:00:00.000Z"),
        ("a-5", "8-K", "2.02", "2026-04-30T11:00:00.000Z"),  # 07:00 ET
    )
    records = _source().normalize(_capture(body))
    assert [(r.event_key, r.report_date, r.report_time) for r in records] == [
        ("a-1", date(2026, 10, 30), "amc"),
        ("a-5", date(2026, 4, 30), "bmo"),
    ]
    # Point in time: the release is known from its acceptance, not from our fetch.
    assert records[0].observed_at == datetime(2026, 10, 30, 20, 30, tzinfo=UTC)
    assert records[0].accession_number == "a-1" and records[0].status == "reported"


def test_sessions():
    assert [session_of(time(h, m)) for h, m in ((9, 29), (9, 30), (15, 59), (16, 0))] == [
        "bmo",
        "dmh",
        "dmh",
        "amc",
    ]


def test_releases_write_once_and_refetches_add_nothing():
    db = FakeClickHouse(exchanges={"XNAS": ("XNAS", "US", "USD")})
    sinks = ClickHouseSinks(V2USStorage(db))
    with ingestion_run(sinks, pipeline="seed", source="eodhd", market_code="USA") as ctx:
        sinks.upsert_instruments(
            [
                InstrumentRecord(
                    ref=InstrumentRef("eodhd_symbol", "AAPL.US", "XNAS", "AAPL", "US"),
                    name="Apple Inc.",
                    product_type="common",
                    currency="USD",
                )
            ],
            provenance=ctx.provenance(source_channel="eodhd:seed", raw_id=None, as_of_time=NOW),
        )
        ctx.succeed_unit("seed", 1)
    body = _submissions(("a-1", "8-K", "2.02", "2026-10-30T20:30:00.000Z"))
    request = CompanyRequest("USA", (CompanyRef("320193", "AAPL"),))
    first = run_binding(BINDING, _source(body), sinks, request)
    assert (first.status, first.rows_written) == ("success", 1)
    [row] = db.rows("fundamentals.earnings_events")
    assert (row["source"], row["event_key"], row["report_time"]) == ("edgar", "a-1", "amc")
    again = run_binding(BINDING, _source(body), sinks, request)
    assert again.rows_written == 0 and len(db.rows("fundamentals.earnings_events")) == 1
