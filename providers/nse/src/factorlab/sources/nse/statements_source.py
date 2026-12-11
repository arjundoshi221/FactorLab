"""NSE results XBRL -> ``fundamentals.filings`` (ADR-0021, F-056).

A ``results`` bundle carries two NSE listings for one symbol and the XBRL documents they
link to that were not stored yet:

* ``integrated`` (``/api/integrated-filing-results``): SEBI Integrated Filings, results
  from Q4 FY25 (filed April 2025) on. Only ``type`` "Integrated Filing- Financials"
  counts; Governance rows are skipped.
* ``legacy`` (``/api/corporates-financial-results``): results up to Q3 FY25.

One filing per document: ``accession_number`` is ``NSE:<document file stem>``,
``accepted_at`` the exchange's dissemination time (IST in the listing, stored as UTC), so
point-in-time readers never see a number before NSE published it. A listing row whose
document is not in the bundle (stored by an earlier run) emits nothing.

Line items: every numeric fact on a plain context, ``taxonomy`` ``ind-as`` for a
consolidated filing and ``ind-as-sa`` for a standalone one (the Ind-AS mapper uses one
basis per company, never a mix). Units: ``INR``, ``INR/shares``, ``shares``, ``pure``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, ClassVar

from factorlab.ingest.datasets import EntityRef, InstrumentRef
from factorlab.ingest.datasets.fundamentals import (
    FinancialStatementsSource,
    FundamentalFilingRecord,
    FundamentalsRow,
    LineItemRecord,
)
from factorlab.ingest.errors import PartialNormalizationError
from factorlab.ingest.provider import RawCapture
from factorlab.sources.nse import xbrl
from factorlab.sources.nse.common import IST, RelayedSource, nse_date, nse_datetime, read_bundle
from factorlab.sources.nse.relay_files import document_key, rows

CONSOLIDATED, STANDALONE = "ind-as", "ind-as-sa"
INTEGRATED_FINANCIALS = "Integrated Filing- Financials"
_QUARTER = {"first": "Q1", "second": "Q2", "third": "Q3", "fourth": "Q4"}


def listing_rows(responses: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Results rows from both listings, as ``{url, accepted_at, consolidated, ...}``."""
    out: list[dict[str, Any]] = []
    for row in rows(responses.get("integrated")):
        if str(row.get("type") or "") != INTEGRATED_FINANCIALS:
            continue
        out.append(
            {
                "url": str(row.get("xbrl") or ""),
                "accepted_at": nse_datetime(row.get("broadcast_Date"))
                or nse_datetime(row.get("creation_Date")),
                "consolidated": str(row.get("consolidated") or ""),
                "period_end": nse_date(row.get("qe_Date")),
                "revised": str(row.get("type_Sub") or "").lower().startswith("revis"),
                "form": "Integrated Filing - Financials",
            }
        )
    for row in rows(responses.get("legacy")):
        out.append(
            {
                "url": str(row.get("xbrl") or ""),
                "accepted_at": nse_datetime(row.get("exchdisstime"))
                or nse_datetime(row.get("broadCastDate"))
                or nse_datetime(row.get("filingDate")),
                "consolidated": str(row.get("consolidated") or ""),
                "period_end": nse_date(row.get("toDate")),
                "revised": str(row.get("reInd") or "N").upper() == "Y",
                "form": "Financial Results",
            }
        )
    return [r for r in out if r["url"].lower().endswith(".xml")]


def _period_type(instance: xbrl.Instance) -> str:
    kind = (instance.meta("TypeOfReportingPeriod") or "").lower()
    if kind.startswith(("year", "annual")):
        return "annual"
    return "quarterly"


def _fiscal(instance: xbrl.Instance) -> tuple[int | None, str | None]:
    fy_end = instance.meta_date("DateOfEndOfFinancialYear")
    quarter = (instance.meta("ReportingQuarter") or "").split(" ", 1)[0].lower()
    return (fy_end.year if fy_end else None), _QUARTER.get(quarter)


class NseFinancialResults(RelayedSource, FinancialStatementsSource):
    dataset: ClassVar[str] = "fundamentals.filings"
    kind = "results"
    taxonomies: ClassVar[frozenset[str]] = frozenset({CONSOLIDATED, STANDALONE})

    def normalize(self, capture: RawCapture) -> Sequence[FundamentalsRow]:
        bundle, isin, hint = read_bundle(capture)
        issuer = EntityRef("isin", isin, "issuer", None)
        records: list[FundamentalsRow] = []
        bad: list[str] = []
        for row in sorted(listing_rows(bundle.responses), key=lambda r: r["url"]):
            document = bundle.documents.get(row["url"])
            if document is None:
                continue
            try:
                instance = xbrl.parse(document)
            except xbrl.XbrlError:
                bad.append(document_key(row["url"]))
                continue
            filed_isin = (instance.meta("ISIN") or isin).upper()
            if filed_isin != isin:
                bad.append(document_key(row["url"]))
                continue
            records += self._filing(issuer, hint, row, instance)
        if bad:
            raise PartialNormalizationError(
                f"{capture.request_key}: unreadable or foreign documents {sorted(bad)}",
                rows=records,
            )
        return records

    def _filing(
        self,
        issuer: EntityRef,
        hint: InstrumentRef,
        row: Mapping[str, Any],
        instance: xbrl.Instance,
    ) -> list[FundamentalsRow]:
        accession = f"NSE:{document_key(row['url'])}"
        consolidated = instance.consolidated
        if consolidated is None:
            consolidated = row["consolidated"].lower().startswith("consolidated")
        taxonomy = CONSOLIDATED if consolidated else STANDALONE
        accepted = row["accepted_at"]
        period_end = instance.meta_date("DateOfEndOfReportingPeriod") or row["period_end"]
        fiscal_year, fiscal_period = _fiscal(instance)
        filing_date: date | None = accepted.astimezone(IST).date() if accepted else None
        if filing_date is None:
            filing_date = period_end
        if filing_date is None:
            return []
        header = FundamentalFilingRecord(
            issuer=issuer,
            accession_number=accession,
            form_type=f"{row['form']} ({'Consolidated' if consolidated else 'Standalone'})",
            filing_date=filing_date,
            filing_url=row["url"],
            period_end=period_end,
            period_type=_period_type(instance),  # type: ignore[arg-type]
            fiscal_year=fiscal_year,
            fiscal_period=fiscal_period,
            is_amendment=bool(row["revised"]),
            issuer_hint=hint,
            accepted_at=accepted,
        )
        items: list[FundamentalsRow] = [
            LineItemRecord(
                issuer,
                accession,
                taxonomy,
                fact.tag,
                fact.period_end,
                fact.value,
                fact.unit,
                period_start=fact.period_start,
                issuer_hint=hint,
            )
            for fact in instance.facts
        ]
        return [header, *items]


__all__ = ["CONSOLIDATED", "STANDALONE", "NseFinancialResults", "listing_rows"]
