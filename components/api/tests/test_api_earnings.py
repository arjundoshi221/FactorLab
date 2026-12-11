"""GET .../instruments/{kind}/{id}/earnings (F-053): merged events, point in time."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi.testclient import TestClient

from factorlab.components.api.app import app
from factorlab.components.api.earnings import Service, merge_events, service
from factorlab.components.api.instruments import Instrument
from factorlab.storage.earnings_store import FiscalPeriod, StoredEstimate, StoredEvent

LISTING, ENTITY = UUID(int=1), UUID(int=9)


def at(y, m, d, h=21):
    return datetime(y, m, d, h, tzinfo=UTC)


def event(source, key, status, *, seen, **values):
    base = {
        "report_date": None,
        "report_time": "unknown",
        "fiscal_year": None,
        "fiscal_quarter": None,
        "period_end": None,
        "eps_actual": None,
        "eps_estimate": None,
        "revenue_actual": None,
        "revenue_estimate": None,
        "eps_basis": "unknown",
        "accession_number": None,
    }
    return StoredEvent(source, key, status, **{**base, **values}, observed_at=seen)


EVENTS = [
    # Vendor: FY2026 Q4 reported (calendar + surprise merged), FY2027 Q1 scheduled.
    event(
        "finnhub",
        "FY2026Q4",
        "reported",
        seen=at(2026, 11, 1),
        report_date=date(2026, 10, 30),
        report_time="amc",
        fiscal_year=2026,
        fiscal_quarter=4,
        period_end=date(2026, 9, 27),
        eps_actual=Decimal("1.85"),
        eps_estimate=Decimal("1.77"),
        revenue_actual=Decimal(102466000000),
        revenue_estimate=Decimal(101700000000),
        eps_basis="adjusted",
    ),
    event(
        "finnhub",
        "FY2027Q1",
        "scheduled",
        seen=at(2026, 12, 6),
        report_date=date(2027, 1, 28),
        report_time="amc",
        fiscal_year=2027,
        fiscal_quarter=1,
        eps_estimate=Decimal("2.35"),
    ),
    # SEC releases: one joins FY2026Q4 by date; an older one has no vendor event and is
    # placed in FY2026 Q3 by the statements' period ends.
    event(
        "edgar",
        "0000320193-26-000101",
        "reported",
        seen=at(2026, 10, 30, 20),
        report_date=date(2026, 10, 30),
        report_time="amc",
        accession_number="0000320193-26-000101",
    ),
    event(
        "edgar",
        "0000320193-26-000085",
        "reported",
        seen=at(2026, 7, 31, 20),
        report_date=date(2026, 7, 31),
        report_time="amc",
        accession_number="0000320193-26-000085",
    ),
]
PERIODS = [FiscalPeriod(date(2026, 6, 27), 2026, 3), FiscalPeriod(date(2026, 9, 27), 2026, 4)]


def estimate(metric, kind, value, *, fy=None, fp=None, bucket="", period=None):
    return StoredEstimate(
        "finnhub",
        metric,
        kind,
        bucket,
        "adjusted" if metric == "eps" else "unknown",
        fy,
        fp,
        period,
        Decimal(value),
        None,
        "",
        "",
        at(2026, 12, 6),
    )


ESTIMATES = [
    estimate("eps", "consensus_mean", "2.35", fy=2027, fp="Q1"),
    estimate("eps", "consensus_mean", "1.77", fy=2026, fp="Q4"),  # already reported
    *(
        estimate("recommendation", "count", n, bucket=b, period=date(2026, 12, 1))
        for b, n in (("strong_buy", 13), ("buy", 24), ("hold", 7), ("sell", 0), ("strong_sell", 0))
    ),
]


class Reader:
    def events(self, entity, *, as_of):
        return [e for e in EVENTS if e.observed_at <= as_of]

    def estimates(self, entity, *, as_of):
        return [e for e in ESTIMATES if e.observed_at <= as_of]

    def fiscal_periods(self, entity):
        return PERIODS


class Instruments:
    def instrument(self, kind, id):
        return Instrument(
            kind=kind,
            id=id,
            listing_id=LISTING,
            security_id=UUID(int=2),
            entity_id=ENTITY,
            symbol="AAPL",
            name="Apple Inc.",
            country="US",
            exchange="XNAS",
            instrument_type="common",
            active=True,
            configured=True,
        )


def get(**params):
    app.dependency_overrides[service] = lambda: Service(Instruments(), Reader())
    try:
        response = TestClient(app).get(
            f"/hub/api/v1/market-data/instruments/listing/{LISTING}/earnings", params=params
        )
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200, response.text
    return response.json()


def test_next_report_history_consensus_and_ratings():
    body = get(as_of="2026-12-07T00:00:00Z")
    assert body["next"]["label"] == "FY2027 Q1"
    assert (body["next"]["report_date"], body["next"]["eps_estimate"]) == ("2027-01-28", 2.35)
    q4, q3 = body["history"]
    assert q4["label"] == "FY2026 Q4" and q4["sources"] == ["edgar", "finnhub"]
    assert q4["eps_surprise_pct"] == 4.52 and q4["accession_number"] == "0000320193-26-000101"
    assert q4["filing_url"].endswith("/320193/000032019326000101/")
    assert (q3["label"], q3["report_date"], q3["eps_actual"]) == ("FY2026 Q3", "2026-07-31", None)
    assert [c["label"] for c in body["consensus"]] == ["FY2027 Q1"]  # Q4 is reported
    assert body["recommendations"][0]["buy"] == 24
    assert body["sources"] == ["edgar", "finnhub"]


def test_point_in_time_hides_what_was_not_yet_known():
    body = get(as_of="2026-10-01T00:00:00Z")
    assert body["next"] is None and body["consensus"] == []
    assert [h["label"] for h in body["history"]] == ["FY2026 Q3"]


def test_releases_without_statements_stand_alone():
    rows = merge_events([EVENTS[3]], [])
    assert len(rows) == 1 and rows[0].fiscal is None and rows[0].report_time == "amc"


def test_no_data_is_an_empty_view():
    class Empty(Reader):
        def events(self, entity, *, as_of):
            return []

        def estimates(self, entity, *, as_of):
            return []

    app.dependency_overrides[service] = lambda: Service(Instruments(), Empty())
    try:
        body = (
            TestClient(app)
            .get(f"/hub/api/v1/market-data/instruments/listing/{LISTING}/earnings")
            .json()
        )
    finally:
        app.dependency_overrides.clear()
    assert body["next"] is None and body["history"] == [] and body["known_at"] is None
