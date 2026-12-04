"""Duration classification and the fiscal calendar (pure).

SEC filers report flows over 3, 6, 9 and 12 months (10-Qs are often year to date), and
52/53-week years make every length a little ragged, so lengths are classified by day
windows. The fiscal calendar is learned from the 12-month periods a filer reports.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable
from datetime import date, timedelta

# Inclusive day counts per span in months; generous for 52/53-week calendars.
SPANS = {3: (80, 100), 6: (170, 195), 9: (260, 285), 12: (350, 380)}
CONTIGUOUS_SLACK = 7  # days allowed between one quarter's end and the next one's start


def months(start: date, end: date) -> int | None:
    """3, 6, 9 or 12 for a recognised span, else None."""
    days = (end - start).days + 1
    for span, (low, high) in SPANS.items():
        if low <= days <= high:
            return span
    return None


def contiguous(previous_end: date, next_start: date) -> bool:
    return 0 < (next_start - previous_end).days <= CONTIGUOUS_SLACK


class FiscalCalendar:
    """Fiscal year ends learned from annual periods; labels any period end.

    ``fiscal_year`` is the calendar year of the fiscal year end, except that a year
    ending in the first week of January belongs to the previous year (52/53-week
    retailers and others whose year "ends December" but closes on the following
    Saturday).
    """

    def __init__(self, year_ends: Iterable[date]) -> None:
        self.year_ends = sorted(set(year_ends))

    @classmethod
    def from_periods(cls, periods: Iterable[tuple[date | None, date]]) -> FiscalCalendar:
        return cls(end for start, end in periods if start is not None and months(start, end) == 12)

    @staticmethod
    def label_year(year_end: date) -> int:
        return year_end.year - 1 if year_end.month == 1 and year_end.day <= 7 else year_end.year

    def _year_end_for(self, end: date) -> date | None:
        """The fiscal year end on or after ``end`` (with slack), extrapolated if needed."""
        if not self.year_ends:
            return None
        index = bisect_left(self.year_ends, end - timedelta(days=CONTIGUOUS_SLACK))
        if index < len(self.year_ends):
            return self.year_ends[index]
        # Past the last known year end: step a year at a time (52-week filers by 364 days).
        last = self.year_ends[-1]
        weekly = len(self.year_ends) > 1 and (last - self.year_ends[-2]).days in (364, 371)
        step = timedelta(days=364 if weekly else 365)
        while last < end - timedelta(days=CONTIGUOUS_SLACK):
            last += step
        return last

    def fiscal_year(self, end: date) -> int | None:
        year_end = self._year_end_for(end)
        return None if year_end is None else self.label_year(year_end)

    def fiscal_quarter(self, end: date) -> int | None:
        year_end = self._year_end_for(end)
        if year_end is None:
            return None
        months_before = round((year_end - end).days / 30.44)
        return max(1, min(4, 4 - round(months_before / 3)))


__all__ = ["CONTIGUOUS_SLACK", "SPANS", "FiscalCalendar", "contiguous", "months"]
