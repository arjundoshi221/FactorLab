"""``fundamentals.earnings_events`` from NSE board-meeting intimations (F-056, ADR-0021).

A listed company must tell the exchange in advance when its board will meet to approve
results (SEBI LODR Reg 29). Each intimation whose purpose or description mentions
financial results becomes one ``scheduled`` event, observed when NSE first disseminated
it. The quarter is the Indian fiscal quarter that ended last before the meeting (fiscal
years run April to March; FY2027 ends March 2027), and ``event_key`` is its fiscal key, so
an India event merges with any other source's view of the same quarter.

Reported results are not taken from here: their figures and dissemination time are the
statements (``NseFinancialResults``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, ClassVar

from factorlab.ingest.datasets import EntityRef
from factorlab.ingest.datasets.earnings import (
    EarningsEventRecord,
    EarningsEventsSource,
    fiscal_key,
)
from factorlab.ingest.provider import RawCapture
from factorlab.sources.nse.common import RelayedSource, nse_date, nse_datetime, read_bundle
from factorlab.sources.nse.relay_files import BundleKind, rows

_RESULTS = re.compile(r"financial\s+results?", re.IGNORECASE)
# Quarter ends of the Indian fiscal year, latest first within a calendar year.
_QUARTER_ENDS = ((12, 31, 3), (9, 30, 2), (6, 30, 1), (3, 31, 4))


def results_quarter(meeting: date) -> tuple[int, int, date]:
    """(fiscal year, fiscal quarter, quarter end) of the quarter last ended before ``meeting``."""
    for year in (meeting.year, meeting.year - 1):
        for month, day, quarter in _QUARTER_ENDS:
            end = date(year, month, day)
            if end < meeting:
                return (year if quarter == 4 else year + 1, quarter, end)
    raise AssertionError("unreachable: a quarter ends every three months")


def _is_results(row: Mapping[str, Any]) -> bool:
    return bool(_RESULTS.search(f"{row.get('bm_purpose') or ''} {row.get('bm_desc') or ''}"))


class NseBoardMeetings(RelayedSource, EarningsEventsSource):
    """Scheduled results dates for India coverage companies, from the relayed bundle."""

    kind: ClassVar[BundleKind] = "board_meetings"

    def normalize(self, capture: RawCapture) -> Sequence[EarningsEventRecord]:
        bundle, isin, hint = read_bundle(capture)
        issuer = EntityRef("isin", isin, "issuer", None)
        notices: dict[tuple[int, int, date], list[tuple[datetime, date]]] = {}
        for row in rows(bundle.responses.get("meetings")):
            meeting = nse_date(row.get("bm_date"))
            seen = nse_datetime(row.get("bm_timestamp"))
            if meeting is None or seen is None or not _is_results(row):
                continue
            notices.setdefault(results_quarter(meeting), []).append((seen, meeting))
        # The latest intimation's date stands (a meeting can move); it is known from the
        # first intimation that named it, never earlier.
        first_seen: dict[tuple[int, int], tuple[datetime, date, date]] = {}
        for (fiscal_year, quarter, period_end), found in notices.items():
            final = max(found)[1]
            known = min(seen for seen, meeting in found if meeting == final)
            first_seen[fiscal_year, quarter] = (known, final, period_end)
        return [
            EarningsEventRecord(
                issuer=issuer,
                event_key=fiscal_key(fiscal_year, quarter),
                status="scheduled",
                observed_at=seen,
                report_date=meeting,
                fiscal_year=fiscal_year,
                fiscal_quarter=quarter,
                period_end=period_end,
                currency="INR",
                issuer_hint=hint,
            )
            for (fiscal_year, quarter), (seen, meeting, period_end) in sorted(first_seen.items())
        ]


__all__ = ["NseBoardMeetings", "results_quarter"]
