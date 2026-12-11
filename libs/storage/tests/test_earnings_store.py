"""ClickHouseEarningsReader (F-053): newest row per source and key, fiscal labels."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from factorlab.storage import earnings_store as es


class Client:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def query(self, sql, parameters=None):
        self.asked.append((sql, parameters))
        table = next(t for t in self.rows if t in sql)

        class Result:
            result_rows = self.rows[table]

        return Result()


def at(day):
    return datetime(2026, 12, day, 4)  # naive, as clickhouse-connect may return


def test_events_keep_the_newest_row_per_source_and_key():
    def row(day, date_):
        return (
            "finnhub",
            "FY2027Q1",
            "scheduled",
            date_,
            "amc",
            2027,
            1,
            None,
            None,
            Decimal("2.35"),
            None,
            None,
            "adjusted",
            None,
            at(day),
        )

    client = Client({"earnings_events": [row(5, date(2027, 1, 28)), row(6, date(2027, 1, 29))]})
    [event] = es.ClickHouseEarningsReader(client).events(UUID(int=1), as_of=at(7))
    assert event.report_date == date(2027, 1, 29) and event.observed_at.tzinfo is UTC
    assert client.asked[0][1]["as_of"] == at(7)


def test_estimates_map_the_no_period_sentinels_back_to_none():
    rows = [
        (
            "finnhub",
            "recommendation",
            "count",
            "buy",
            "unknown",
            0,
            "",
            date(2026, 12, 1),
            Decimal(24),
            None,
            "",
            "",
            at(6),
        )
    ]
    [item] = es.ClickHouseEarningsReader(Client({"fundamentals.estimates": rows})).estimates(
        UUID(int=1), as_of=at(7)
    )
    assert (item.fiscal_year, item.fiscal_period, item.value) == (None, None, Decimal(24))


def test_fiscal_periods_label_the_annual_report_as_q4():
    rows = [(date(2026, 9, 27), 2026, "FY"), (date(2026, 6, 27), 2026, "Q3")]
    periods = es.ClickHouseEarningsReader(Client({"fundamentals.filings": rows})).fiscal_periods(
        UUID(int=1)
    )
    assert [(p.period_end.month, p.fiscal_quarter) for p in periods] == [(6, 3), (9, 4)]
