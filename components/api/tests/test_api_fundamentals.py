"""GET .../instruments/{kind}/{id}/fundamentals (F-052): statement blocks, point in time."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi.testclient import TestClient

from factorlab.components.api.app import app
from factorlab.components.api.fundamentals import Service, service
from factorlab.components.api.instruments import Instrument
from factorlab.fundamentals import (
    InMemoryFundamentalsReader,
    ReportedFact,
    UsGaapMapper,
    standardize_history,
)

LISTING = UUID(int=1)
ENTITY = UUID(int=9)
S, Q1, Q2, Q3, Q4 = (
    date(2024, 10, 1),
    date(2024, 12, 31),
    date(2025, 3, 31),
    date(2025, 6, 30),
    date(2025, 9, 30),
)


def at(y, m, d):
    return datetime(y, m, d, 21, tzinfo=UTC)


def fact(tag, start, end, value, accepted, filing, unit="USD"):
    return ReportedFact(
        entity=str(ENTITY),
        filing=filing,
        accepted_at=accepted,
        tag=f"us-gaap:{tag}",
        period_start=start,
        period_end=end,
        value=Decimal(str(value)),
        unit=unit,
    )


FACTS = [
    fact("Revenues", S, Q1, 100, at(2025, 2, 1), "q1"),
    fact("Revenues", S, Q2, 210, at(2025, 5, 1), "q2"),
    fact("Revenues", S, Q3, 330, at(2025, 8, 1), "q3"),
    fact("Revenues", S, Q4, 460, at(2025, 11, 15), "fy"),
    fact("Revenues", S, Q4, 470, at(2026, 1, 10), "fy-a"),
    fact("NetIncomeLoss", S, Q4, 50, at(2025, 11, 15), "fy"),
    fact("Assets", None, Q4, 5000, at(2025, 11, 15), "fy"),
    fact("Assets", None, Q3, 4800, at(2025, 8, 1), "q3"),
    fact("EarningsPerShareDiluted", S, Q1, "0.5", at(2025, 2, 1), "q1", "USD/shares"),
]


class Instruments:
    def instrument(self, kind, id):
        return Instrument(
            kind=kind,
            id=id,
            listing_id=LISTING,
            security_id=UUID(int=2),
            entity_id=ENTITY,
            symbol="ACME",
            name="Acme Corp",
            country="US",
            exchange="NYSE",
            instrument_type="common",
            active=True,
            configured=True,
        )


def client():
    reader = InMemoryFundamentalsReader(standardize_history(FACTS, UsGaapMapper()))
    app.dependency_overrides[service] = lambda: Service(Instruments(), reader)
    return TestClient(app)


def get(**params):
    try:
        response = client().get(
            f"/hub/api/v1/market-data/instruments/listing/{LISTING}/fundamentals", params=params
        )
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200, response.text
    return response.json()


def row(body, statement, metric):
    block = next(b for b in body["statements"] if b["statement"] == statement)
    return next(r for r in block["rows"] if r["metric"] == metric)


def test_quarters_with_balance_sheet_at_the_same_period_ends():
    body = get(basis="quarter", as_of="2025-12-31T00:00:00Z")
    assert body["periods"] == ["2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30"]
    assert body["labels"] == ["FY2025 Q1", "FY2025 Q2", "FY2025 Q3", "FY2025 Q4"]
    revenue = row(body, "income", "revenue")
    assert revenue["values"] == [100, 110, 120, 130]
    assert revenue["methods"][1] == "ytd_difference" and revenue["methods"][3] == "fy_minus_9m"
    assert row(body, "balance", "total_assets")["values"] == [None, None, 4800, 5000]
    assert row(body, "income", "eps_diluted")["unit"] == "per_share"
    assert body["currency"] == "USD" and body["symbol"] == "ACME"
    assert body["known_at"] == "2025-11-15T21:00:00Z"
    assert body["chart"] == ["revenue", "eps_diluted"]  # net income is annual-only here
    assert [b["statement"] for b in body["statements"]] == ["income", "balance"]


def test_a_later_restatement_shows_only_after_it_was_filed():
    before = get(basis="annual", as_of="2025-12-31T00:00:00Z")
    after = get(basis="annual", as_of="2026-02-01T00:00:00Z")
    assert row(before, "income", "revenue")["values"] == [460]
    assert row(after, "income", "revenue")["values"] == [470]
    assert after["labels"] == ["FY2025"]


def test_periods_limit_and_validation():
    body = get(basis="quarter", periods=2)
    assert body["periods"] == ["2025-06-30", "2025-09-30"]
    bad = client().get(
        f"/hub/api/v1/market-data/instruments/listing/{LISTING}/fundamentals?basis=instant"
    )
    app.dependency_overrides.clear()
    assert bad.status_code == 422


def test_no_fundamentals_is_an_empty_view_not_an_error():
    reader = InMemoryFundamentalsReader([])
    app.dependency_overrides[service] = lambda: Service(Instruments(), reader)
    try:
        body = (
            TestClient(app)
            .get(f"/hub/api/v1/market-data/instruments/listing/{LISTING}/fundamentals")
            .json()
        )
    finally:
        app.dependency_overrides.clear()
    assert body["periods"] == [] and body["statements"] == [] and body["known_at"] is None


def test_an_indian_listing_reads_the_ind_as_mapping():
    from factorlab.fundamentals import IND_AS_MAPPING_VERSION, IndAsMapper

    class India(Instruments):
        def instrument(self, kind, id):
            return super().instrument(kind, id).model_copy(update={"country": "IN"})

    jun, sep = date(2026, 6, 30), date(2026, 9, 30)
    facts = [
        ReportedFact(
            str(ENTITY),
            "q1",
            at(2026, 7, 17),
            "ind-as:RevenueFromOperations",
            jun,
            Decimal(100),
            "INR",
            date(2026, 4, 1),
        ),
        ReportedFact(
            str(ENTITY),
            "q2",
            at(2026, 10, 30),
            "ind-as:RevenueFromOperations",
            sep,
            Decimal(120),
            "INR",
            date(2026, 7, 1),
        ),
        # Every SEBI filing also reports the year to date, which fixes the April year.
        ReportedFact(
            str(ENTITY),
            "q2",
            at(2026, 10, 30),
            "ind-as:RevenueFromOperations",
            sep,
            Decimal(220),
            "INR",
            date(2026, 4, 1),
        ),
    ]
    india = InMemoryFundamentalsReader(standardize_history(facts, IndAsMapper()))
    us = InMemoryFundamentalsReader([])
    app.dependency_overrides[service] = lambda: Service(
        India(), us, readers={IND_AS_MAPPING_VERSION: india}
    )
    try:
        response = TestClient(app).get(
            f"/hub/api/v1/market-data/instruments/listing/{LISTING}/fundamentals"
        )
    finally:
        app.dependency_overrides.clear()
    body = response.json()
    assert body["mapping"] == "ind-as-1" and body["currency"] == "INR"
    assert body["periods"] == ["2026-06-30", "2026-09-30"]
    (income,) = body["statements"]
    assert income["rows"][0]["metric"] == "revenue" and income["rows"][0]["values"] == [100, 120]
    assert body["labels"] == ["FY2027 Q1", "FY2027 Q2"]
