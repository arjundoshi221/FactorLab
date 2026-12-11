"""Point-in-time shareholding and corporate action reads (F-056)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from factorlab.storage.company_events_store import (
    CORPORATE_ACTIONS_SQL,
    SHAREHOLDING_SQL,
    ClickHouseCompanyEventsReader,
)

ENTITY = UUID(int=1)
SEP, JUN = date(2026, 9, 30), date(2026, 6, 30)


class Client:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def query(self, sql, parameters=None):
        self.calls.append((sql, parameters))
        rows = self.rows

        class Result:
            result_rows = rows

        return Result()


def at(day):
    return datetime(2026, 10, day, 10, tzinfo=UTC)


def test_a_revision_replaces_the_original_and_periods_come_newest_first():
    rows = [
        (JUN, "promoter", Decimal("50.48"), False, datetime(2026, 7, 16, 14), b"nse"),
        (SEP, "promoter", Decimal("50.44"), False, at(21), "nse"),
        (SEP, "public", Decimal("49.56"), False, at(21), "nse"),
        (SEP, "promoter", Decimal("50.40"), True, at(25), "nse"),
    ]
    client = Client(rows)
    found = ClickHouseCompanyEventsReader(client).shareholding(ENTITY, as_of=at(30))
    assert [(r.period_end, r.category, r.percent, r.revised) for r in found] == [
        (SEP, "public", Decimal("49.56"), False),
        (SEP, "promoter", Decimal("50.40"), True),
        (JUN, "promoter", Decimal("50.48"), False),
    ]
    assert found[-1].observed_at.tzinfo is UTC and found[-1].source == "nse"
    assert client.calls[0] == (SHAREHOLDING_SQL, {"entity": ENTITY, "as_of": at(30)})


def test_corporate_actions_decode_fixed_strings():
    rows = [
        (date(2026, 6, 5), "dividend", None, None, None, Decimal(6), b"INR", "Dividend", "nse"),
        (date(2024, 10, 28), "split", None, 2, 1, None, None, "Bonus 1:1", "nse"),
    ]
    client = Client(rows)
    found = ClickHouseCompanyEventsReader(client).corporate_actions(UUID(int=2), as_of=at(30))
    assert found[0].currency == "INR" and found[0].cash_amount == Decimal(6)
    assert (found[1].split_from, found[1].split_to, found[1].currency) == (2, 1, None)
    assert client.calls[0][0] == CORPORATE_ACTIONS_SQL
