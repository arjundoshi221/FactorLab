"""IndAsMapper (F-056): NSE results facts -> canonical metrics, one basis per company."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from factorlab.fundamentals import (
    IND_AS_MAPPING_VERSION,
    IndAsMapper,
    ReportedFact,
    mapper_for,
    standardize_history,
)

E = "entity-1"


def at(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 14, 0, tzinfo=UTC)


def f(
    tag: str,
    start: date | None,
    end: date,
    value: str,
    accepted: datetime,
    filing: str,
    *,
    taxonomy: str = "ind-as",
    unit: str = "INR",
) -> ReportedFact:
    return ReportedFact(E, filing, accepted, f"{taxonomy}:{tag}", end, Decimal(value), unit, start)


def get(values: Any, metric: str, basis: str, end: date) -> Any:
    found = [v for v in values if (v.metric, v.basis, v.period_end) == (metric, basis, end)]
    assert len(found) <= 1
    return found[0] if found else None


Q1 = (date(2026, 4, 1), date(2026, 6, 30))
Q2 = (date(2026, 7, 1), date(2026, 9, 30))
H1 = (date(2026, 4, 1), date(2026, 9, 30))


def _two_quarters(taxonomy: str = "ind-as", scale: int = 1) -> list[ReportedFact]:
    t1, t2 = at(2026, 7, 17), at(2026, 10, 30)
    s = scale
    return [
        f("RevenueFromOperations", *Q1, str(100 * s), t1, "q1", taxonomy=taxonomy),
        f("RevenueFromOperations", *Q2, str(120 * s), t2, "q2", taxonomy=taxonomy),
        f("RevenueFromOperations", *H1, str(220 * s), t2, "q2", taxonomy=taxonomy),
        f(
            "ProfitOrLossAttributableToOwnersOfParent",
            *Q1,
            str(10 * s),
            t1,
            "q1",
            taxonomy=taxonomy,
        ),
        f("ProfitLossForPeriod", *Q2, str(13 * s), t2, "q2", taxonomy=taxonomy),
        f(
            "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
            *Q2,
            "21.84",
            t2,
            "q2",
            taxonomy=taxonomy,
            unit="INR/shares",
        ),
        # Half-yearly balance sheet and cash flow (Q2 filing only).
        f("Assets", None, date(2026, 9, 30), str(5000 * s), t2, "q2", taxonomy=taxonomy),
        f("CashFlowsFromUsedInOperatingActivities", *H1, str(90 * s), t2, "q2", taxonomy=taxonomy),
        f(
            "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
            *H1,
            str(50 * s),
            t2,
            "q2",
            taxonomy=taxonomy,
        ),
    ]


def test_registered_for_the_nse_taxonomy() -> None:
    mapper = mapper_for("ind-as")
    assert isinstance(mapper, IndAsMapper)
    assert mapper.version == IND_AS_MAPPING_VERSION == "ind-as-1"
    assert {"revenue", "net_income", "eps_diluted", "total_assets", "cfo", "fcf"} <= set(
        mapper.metrics
    )


def test_quarters_half_year_balance_sheet_and_cash_flow() -> None:
    values = IndAsMapper().map(_two_quarters())
    assert get(values, "revenue", "quarter", Q2[1]).value == Decimal(120)
    q1 = get(values, "revenue", "quarter", Q1[1])
    assert q1.value == Decimal(100) and q1.currency == "INR"
    # Net income prefers the owners' share, then falls back to profit for the period.
    assert get(values, "net_income", "quarter", Q1[1]).value == Decimal(10)
    assert get(values, "net_income", "quarter", Q2[1]).value == Decimal(13)
    eps = get(values, "eps_diluted", "quarter", Q2[1])
    assert eps.value == Decimal("21.84") and eps.unit == "per_share" and eps.currency == "INR"
    assert get(values, "total_assets", "instant", date(2026, 9, 30)).value == Decimal(5000)
    # Cash flow is six-monthly: no single quarter, no TTM, but formulas still apply.
    assert get(values, "cfo", "quarter", Q2[1]) is None
    assert not [v for v in values if v.metric == "cfo" and v.basis == "ttm"]
    assert get(values, "revenue", "quarter", Q2[1]).fiscal_year == 2027  # FY Apr 2026-Mar 2027
    assert get(values, "revenue", "quarter", Q2[1]).fiscal_quarter == 2


def test_fiscal_year_four_quarters_and_ttm() -> None:
    facts = []
    ends = [date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31)]
    starts = [date(2025, 4, 1), date(2025, 7, 1), date(2025, 10, 1), date(2026, 1, 1)]
    for i, (s, e) in enumerate(zip(starts, ends, strict=True)):
        facts.append(
            f("RevenueFromOperations", s, e, str(100 + i), at(e.year, e.month, 28), f"q{i}")
        )
    facts.append(
        f(
            "RevenueFromOperations",
            date(2025, 4, 1),
            date(2026, 3, 31),
            "406",
            at(2026, 4, 24),
            "q3",
        )
    )
    values = IndAsMapper().map(facts)
    assert get(values, "revenue", "ttm", date(2026, 3, 31)).value == Decimal(406)
    annual = get(values, "revenue", "annual", date(2026, 3, 31))
    assert annual.value == Decimal(406) and annual.fiscal_year == 2026
    assert get(values, "revenue", "quarter", date(2026, 3, 31)).fiscal_quarter == 4


def test_consolidated_wins_and_standalone_is_the_fallback() -> None:
    standalone = _two_quarters(taxonomy="ind-as-sa", scale=1)
    consolidated = _two_quarters(taxonomy="ind-as", scale=2)
    only_standalone = IndAsMapper().map(standalone)
    assert get(only_standalone, "revenue", "quarter", Q2[1]).value == Decimal(120)
    assert get(only_standalone, "revenue", "quarter", Q2[1]).source_tags == (
        "ind-as:RevenueFromOperations",
    )
    both = IndAsMapper().map(standalone + consolidated)
    assert get(both, "revenue", "quarter", Q2[1]).value == Decimal(240)  # never a mix
    assert {v.value for v in both if v.metric == "revenue" and v.basis == "quarter"} == {
        Decimal(200),
        Decimal(240),
    }


def test_banks_map_total_income_interest_and_deposits() -> None:
    t = at(2026, 10, 17)
    facts = [
        f("Income", *Q2, "1300", t, "b"),
        f("InterestEarned", *Q2, "950", t, "b"),
        f("InterestExpended", *Q2, "500", t, "b"),
        f("ProfitLossForThePeriod", *Q2, "207", t, "b"),
        f(
            "DilutedEarningsPerShareAfterExtraordinaryItems",
            *Q2,
            "13.41",
            t,
            "b",
            unit="INR/shares",
        ),
        f("Deposits", None, Q2[1], "33000", t, "b"),
        f("Capital", None, Q2[1], "15", t, "b"),
        f("ReservesAndSurplus", None, Q2[1], "6000", t, "b"),
        f("Borrowings", None, Q2[1], "5900", t, "b"),
    ]
    values = IndAsMapper().map(facts)
    assert get(values, "revenue", "quarter", Q2[1]).value == Decimal(1300)
    assert get(values, "net_interest_income", "quarter", Q2[1]).value == Decimal(450)
    assert get(values, "net_income", "quarter", Q2[1]).value == Decimal(207)
    assert get(values, "eps_diluted", "quarter", Q2[1]).value == Decimal("13.41")
    assert get(values, "deposits", "instant", Q2[1]).value == Decimal(33000)
    assert get(values, "shareholders_equity", "instant", Q2[1]).value == Decimal(6015)
    assert get(values, "total_debt", "instant", Q2[1]).value == Decimal(5900)


def test_fcf_and_history_are_point_in_time() -> None:
    facts = _two_quarters()
    values = IndAsMapper().map(facts)
    fcf = get(values, "fcf", "quarter", H1[1])  # a six-month value is not a quarter
    assert fcf is None
    history = standardize_history(facts, IndAsMapper())
    first = [v for v in history if v.metric == "revenue" and v.period_end == Q1[1]]
    assert first[0].as_of == at(2026, 7, 17)  # known from the Q1 filing, not the Q2 one


def test_an_old_quarter_without_year_to_date_is_labelled_by_the_fixed_calendar() -> None:
    old = (date(2024, 10, 1), date(2024, 12, 31))
    facts = [*_two_quarters(), f("RevenueFromOperations", *old, "90", at(2025, 1, 16), "old")]
    label = get(IndAsMapper().map(facts), "revenue", "quarter", old[1])
    assert (label.fiscal_year, label.fiscal_quarter) == (2025, 3)  # FY Apr 2024-Mar 2025


def test_us_facts_are_ignored() -> None:
    us = ReportedFact(
        E, "x", at(2026, 1, 1), "us-gaap:Revenues", date(2025, 12, 31), Decimal(1), "USD"
    )
    assert IndAsMapper().map([us]) == []
