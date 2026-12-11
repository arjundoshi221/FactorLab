"""SEC EDGAR -> ``fundamentals.earnings_events`` (F-053): earnings releases from 8-K Item 2.02.

One ``submissions:CIK##########`` unit per company (``data.sec.gov/submissions``). Every
original 8-K whose items include 2.02 ("Results of Operations and Financial Condition")
is an earnings release. Its record carries the regulator's exact acceptance time:

* ``observed_at`` = acceptance (the moment the release became public, point in time);
* ``report_date`` / ``report_time`` = the New York date and session of that moment
  (``bmo`` before 09:30, ``amc`` from 16:00, else ``dmh``);
* ``event_key`` = the accession number. The fiscal quarter is not in the header; readers
  infer it from the issuer's statement period ends.

The submissions ``recent`` block covers at least a year and up to ~1,000 filings, so a
first run backfills several years of release dates for most issuers.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import time
from typing import ClassVar

from factorlab.calendars.us import NY
from factorlab.ingest.datasets import EntityRef, FetchUnit
from factorlab.ingest.datasets.earnings import (
    EarningsEventRecord,
    EarningsEventsSource,
    ReportTime,
)
from factorlab.ingest.datasets.fundamentals import CompanyRequest
from factorlab.ingest.errors import NormalizationError
from factorlab.ingest.provider import RawCapture
from factorlab.sources.edgar.fundamentals_source import (
    EdgarHttpSource,
    _accepted,
    capture_issuer,
    json_object,
)

RELEASE_ITEM = "2.02"
RELEASE_FORMS = frozenset({"8-K"})  # amendments correct a release; they are not new ones
OPEN, CLOSE = time(9, 30), time(16, 0)


def session_of(moment: time) -> ReportTime:
    if moment < OPEN:
        return "bmo"
    return "amc" if moment >= CLOSE else "dmh"


class EdgarEarningsReleases(EdgarHttpSource, EarningsEventsSource):
    provider: ClassVar[str] = "edgar"
    dataset: ClassVar[str] = "fundamentals.earnings_events"

    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        return self._company_units(request, ("submissions",))

    def normalize(self, capture: RawCapture) -> Sequence[EarningsEventRecord]:
        payload = json_object(capture)
        recent = (payload.get("filings") or {}).get("recent")
        if not isinstance(recent, dict):
            raise NormalizationError(f"{capture.request_key}: response has no filings.recent")
        cik, hint = capture_issuer(capture)
        issuer = EntityRef("cik", cik, "issuer", str(payload.get("name") or "") or None)
        columns = ("accessionNumber", "form", "items", "acceptanceDateTime")
        records: dict[str, EarningsEventRecord] = {}
        for accession, form, items, accepted in zip(
            *(recent.get(name) or [] for name in columns), strict=False
        ):
            if not accession or str(form or "") not in RELEASE_FORMS:
                continue
            if RELEASE_ITEM not in {i.strip() for i in str(items or "").split(",")}:
                continue
            moment = _accepted(accepted)
            if moment is None:
                continue
            local = moment.astimezone(NY)
            records[str(accession)] = EarningsEventRecord(
                issuer=issuer,
                event_key=str(accession),
                status="reported",
                observed_at=moment,
                report_date=local.date(),
                report_time=session_of(local.time()),
                accession_number=str(accession),
                issuer_hint=hint,
            )
        return [records[key] for key in sorted(records)]


__all__ = ["RELEASE_ITEM", "EdgarEarningsReleases", "session_of"]
