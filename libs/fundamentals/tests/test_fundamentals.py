"""Standardization: tag priority, single quarters from year-to-date values, TTM, formulas,
fiscal labels, and point-in-time history across a restatement (F-052)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

import factorlab.fundamentals
from factorlab.fundamentals import (
    FiscalCalendar,
    InMemoryFundamentalsReader,
    ReportedFact,
    UsGaapMapper,
    as_of,
    load_concepts,
    months,
    standardize_history,
)

E = "entity-1"


def at(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 21, 0, tzinfo=UTC)


def fact(tag, start, end, value, accepted, filing, unit="USD"):
    return ReportedFact(
        entity=E,
        filing=filing,
        accepted_at=accepted,
        tag=tag if ":" in tag else f"us-gaap:{tag}",
        period_start=start,
        period_end=end,
        value=Decimal(str(value)),
        unit=unit,
    )


# A September fiscal year (FY2025 = 2024-10-01 .. 2025-09-30). Q3 is reported only year to
# date; Q4 only inside the annual figure; the 10-K is later amended.
S = date(2024, 10, 1)
Q1, Q2, Q3, Q4 = date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30)
FACTS = [
    fact("Revenues", S, Q1, 100, at(2025, 2, 1), "q1"),
    fact("CostOfRevenue", S, Q1, 60, at(2025, 2, 1), "q1"),
    fact("Revenues", date(2025, 1, 1), Q2, 110, at(2025, 5, 1), "q2"),
    fact("Revenues", S, Q2, 210, at(2025, 5, 1), "q2"),
    fact("Revenues", S, Q3, 330, at(2025, 8, 1), "q3"),
    fact("Revenues", S, Q4, 460, at(2025, 11, 15), "fy"),
    fact("Revenues", S, Q4, 470, at(2026, 1, 10), "fy-a"),  # restated in a 10-K/A
    fact("Assets", None, Q4, 5000, at(2025, 11, 15), "fy"),
    fact(
        "EarningsPerShareDiluted", date(2025, 1, 1), Q2, "1.10", at(2025, 5, 1), "q2", "USD/shares"
    ),
    fact("SalesRevenueNet", S, Q1, 999, at(2025, 2, 1), "q1"),  # lower-priority tag: ignored
]


def by(values, metric, basis, end):
    return next(
        v for v in values if v.metric == metric and v.basis == basis and v.period_end == end
    )


def test_package_exports():
    assert "UsGaapMapper" in factorlab.fundamentals.__all__


def test_span_classification_tolerates_52_53_week_years():
    assert months(date(2024, 9, 29), date(2024, 12, 28)) == 3
    assert months(date(2024, 9, 29), date(2025, 9, 27)) == 12
    assert months(date(2024, 9, 29), date(2025, 6, 28)) == 9
    assert months(date(2024, 1, 1), date(2024, 2, 15)) is None


def test_fiscal_calendar_labels_quarters_and_early_january_year_ends():
    calendar = FiscalCalendar([date(2024, 9, 30), date(2025, 9, 30)])
    assert calendar.fiscal_year(Q1) == 2025 and calendar.fiscal_quarter(Q1) == 1
    assert calendar.fiscal_quarter(Q3) == 3 and calendar.fiscal_quarter(Q4) == 4
    assert calendar.fiscal_year(date(2026, 3, 31)) == 2026  # extrapolated past the last FY
    assert FiscalCalendar.label_year(date(2025, 1, 3)) == 2024


def test_quarters_ttm_and_formulas_from_known_facts():
    values = UsGaapMapper().map([f for f in FACTS if f.filing != "fy-a"])
    assert by(values, "revenue", "quarter", Q1).value == 100
    assert by(values, "revenue", "quarter", Q1).source_tags == ("us-gaap:Revenues",)
    q2 = by(values, "revenue", "quarter", Q2)
    assert (q2.value, q2.method) == (110, "reported")  # reported quarter beats 210 - 100
    q3 = by(values, "revenue", "quarter", Q3)
    assert (q3.value, q3.method, q3.period_start) == (120, "ytd_difference", date(2025, 4, 1))
    q4 = by(values, "revenue", "quarter", Q4)
    assert (q4.value, q4.method, q4.fiscal_quarter) == (130, "fy_minus_9m", 4)
    ttm = by(values, "revenue", "ttm", Q4)
    assert (ttm.value, ttm.method, ttm.period_start) == (460, "sum_4q", S)
    assert by(values, "revenue", "annual", Q4).fiscal_year == 2025
    gross = by(values, "gross_profit", "quarter", Q1)
    assert (gross.value, gross.method) == (40, "formula")
    assert by(values, "total_assets", "instant", Q4).value == 5000
    eps = by(values, "eps_diluted", "quarter", Q2)
    assert (eps.value, eps.unit, eps.currency) == (Decimal("1.10"), "per_share", "USD")


def test_history_is_point_in_time_across_a_restatement():
    history = standardize_history(FACTS, UsGaapMapper())
    before = as_of(history, at(2025, 12, 31))
    after = as_of(history, at(2026, 1, 31))
    assert by(before, "revenue", "quarter", Q4).value == 130
    assert by(after, "revenue", "quarter", Q4).value == 140
    assert by(after, "revenue", "annual", Q4).value == 470
    # Nothing about Q4 was knowable before the 10-K.
    assert not [v for v in as_of(history, at(2025, 9, 30)) if v.period_end == Q4]
    # Each version is stamped with the moment its newest input became public.
    versions = [
        v for v in history if v.metric == "revenue" and v.basis == "quarter" and v.period_end == Q4
    ]
    assert [(v.value, v.as_of) for v in versions] == [
        (130, at(2025, 11, 15)),
        (140, at(2026, 1, 10)),
    ]


def test_emit_after_writes_only_new_knowledge():
    later = standardize_history(FACTS, UsGaapMapper(), emit_after=at(2025, 12, 1))
    assert {v.as_of for v in later} == {at(2026, 1, 10)}
    assert {(v.metric, v.basis) for v in later} >= {("revenue", "quarter"), ("revenue", "annual")}


def test_weighted_shares_are_never_differenced_or_summed():
    shares = [
        fact(
            "WeightedAverageNumberOfDilutedSharesOutstanding",
            S,
            Q1,
            10,
            at(2025, 2, 1),
            "q1",
            "shares",
        ),
        fact(
            "WeightedAverageNumberOfDilutedSharesOutstanding",
            S,
            Q2,
            11,
            at(2025, 5, 1),
            "q2",
            "shares",
        ),
    ]
    values = UsGaapMapper().map(shares)
    assert [(v.basis, v.period_end) for v in values if v.metric == "shares_diluted_weighted"] == [
        ("quarter", Q1)
    ]


def test_dominant_currency_only():
    values = UsGaapMapper().map(
        [*FACTS[:2], fact("Revenues", S, Q1, 5, at(2025, 2, 1), "q1", "EUR")]
    )
    assert by(values, "revenue", "quarter", Q1).value == 100


def test_reader_is_point_in_time():
    reader = InMemoryFundamentalsReader(standardize_history(FACTS, UsGaapMapper()))
    frame = reader.history(E, basis="quarter", as_of=at(2025, 12, 31), metrics=["revenue"])
    assert [v.value for v in frame.series("revenue")] == [100, 110, 120, 130]
    assert reader.history(E, basis="quarter", as_of=at(2025, 12, 31), periods=2).periods() == [
        Q3,
        Q4,
    ]


def test_concept_map_rejects_unknown_formula_terms():
    with pytest.raises(ValueError, match="unknown metrics"):
        load_concepts(
            "metrics:\n  a: {statement: income, kind: duration, unit: currency, tags: [], formula: [[1, b]]}\n",
            default_taxonomy="us-gaap",
        )


def test_shipped_concept_map_loads_and_covers_the_model_drivers():
    metrics = UsGaapMapper().metrics
    needed = {
        "revenue",
        "cost_of_revenue",
        "operating_income",
        "net_income",
        "eps_diluted",
        "receivables",
        "inventory",
        "payables",
        "ppe_net",
        "d_and_a",
        "sbc",
        "capex",
        "short_term_debt",
        "long_term_debt",
        "interest_expense",
        "income_tax",
        "dividends_paid",
        "buybacks",
        "shares_diluted_weighted",
        "cash",
        "total_assets",
        "total_liabilities",
        "total_equity",
        "cfo",
        "fcf",
    }
    assert needed <= metrics.keys()
    assert len(metrics) >= 70
