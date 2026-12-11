"""SEC EDGAR -> ``fundamentals.filings`` (docs/architecture/07 §6, P8; F-052).

Two units per company, in this order:

* ``companyfacts:CIK##########`` (``data.sec.gov/api/xbrl/companyfacts``): every fact in a
  configured taxonomy becomes a line item; filings are derived from the facts' accession
  numbers (form, filed date, fiscal year/period). Company facts do not carry the
  acceptance time.
* ``submissions:CIK##########`` (``data.sec.gov/submissions``): the filing headers of the
  most recent filings (SEC's ``filings.recent`` block, at least a year and up to ~1,000
  filings), with ``acceptanceDateTime``, the report date and the form. Written second, so
  its header fields win; fields it does not know (fiscal year and period) are kept from
  company facts by the sink.

SEC requires a self-identifying User-Agent on every request; it is read through
``get_secret`` and a missing one is ``AuthRequired``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar

import requests
from pydantic import Field

from factorlab.core.secrets import get_secret
from factorlab.ingest.bindings import ProviderSettings
from factorlab.ingest.datasets import Capabilities, EntityRef, FetchUnit, InstrumentRef
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    CompanyRequest,
    FinancialStatementsSource,
    FundamentalFilingRecord,
    FundamentalsRow,
    LineItemRecord,
)
from factorlab.ingest.errors import AuthRequired, NormalizationError, TransientError
from factorlab.ingest.provider import RawCapture
from factorlab.ingest.ratelimit import SlidingWindowLimiter
from factorlab.ingest.transport import raise_for_status

_PERIOD = {
    "FY": "annual",
    "Q1": "quarterly",
    "Q2": "quarterly",
    "Q3": "quarterly",
    "Q4": "quarterly",
}
_ANNUAL_FORMS = ("10-K", "10-KT", "20-F", "40-F")
_QUARTERLY_FORMS = ("10-Q", "10-QT")
FINANCIAL_FORMS = (
    "10-K",
    "10-K/A",
    "10-KT",
    "10-Q",
    "10-Q/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
    "8-K",
    "8-K/A",
    "6-K",
)
# Forms that change the XBRL statements (companyfacts); 8-K / 6-K headers do not.
STATEMENT_FORMS = tuple(f for f in FINANCIAL_FORMS if not f.startswith(("8-K", "6-K")))


class EdgarSettings(ProviderSettings):
    base_url_data: str = "https://data.sec.gov"
    base_url_www: str = "https://www.sec.gov"
    user_agent_env: str = "EDGAR_USER_AGENT"
    requests_per_second: int = Field(default=10, ge=1, le=10)  # SEC fair-access ceiling
    taxonomies: tuple[str, ...] = ("us-gaap", "ifrs-full")
    tags: tuple[str, ...] = ()  # empty = every concept
    # Forms whose headers the submissions unit records (8-Ks carry earnings releases).
    filing_forms: tuple[str, ...] = FINANCIAL_FORMS
    # Forms that make ``changed_since`` report a filer (a refetch of its statements).
    statement_forms: tuple[str, ...] = STATEMENT_FORMS
    timeout: float = 60.0


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _accepted(value: Any) -> datetime | None:
    """``2024-11-01T06:01:36.000Z`` -> aware UTC datetime (SEC reports UTC)."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _value(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _form_period(form: str) -> str:
    base = form.removesuffix("/A")
    if base in _ANNUAL_FORMS:
        return "annual"
    if base in _QUARTERLY_FORMS:
        return "quarterly"
    return "other"


class EdgarHttpSource:
    """SEC transport shared by the EDGAR engine sources: User-Agent, throttle, captures."""

    settings_model: ClassVar[type[EdgarSettings]] = EdgarSettings
    capabilities: ClassVar[Capabilities] = Capabilities(markets=frozenset({"USA"}))

    def __init__(
        self,
        settings: EdgarSettings,
        *,
        instance: str = "edgar",
        session: requests.Session | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        secret: Callable[[str, str], str | None] = get_secret,
    ) -> None:
        self.settings = settings
        self.instance = instance
        self.session = session or requests.Session()
        self.limiter = SlidingWindowLimiter([(1.0, settings.requests_per_second)])
        self._clock = clock
        self._secret = secret

    def _company_units(self, request: CompanyRequest, kinds: Sequence[str]) -> list[FetchUnit]:
        units: list[FetchUnit] = []
        for company in dict.fromkeys(request.companies):
            padded = _padded_cik(company)
            params = {
                "cik": padded,
                "ticker": company.ticker or "",
                "country": company.country_code,
            }
            for kind in kinds:
                units.append(
                    FetchUnit(
                        f"{kind}:{padded}",
                        f"{self.instance}:{kind}",
                        params={**params, "kind": kind},
                    )
                )
        return units

    def _url(self, kind: str, cik: str) -> str:
        base = self.settings.base_url_data.rstrip("/")
        if kind == "submissions":
            return f"{base}/submissions/CIK{cik}.json"
        return f"{base}/api/xbrl/companyfacts/CIK{cik}.json"

    def _get(self, url: str, key: str) -> requests.Response:
        agent = (self._secret(self.settings.user_agent_env, "") or "").strip()
        if not agent:
            raise AuthRequired(f"{self.settings.user_agent_env} is missing; SEC requires one")
        self.limiter.acquire()
        try:
            response = self.session.get(
                url,
                headers={"User-Agent": agent, "Accept-Encoding": "gzip, deflate"},
                timeout=self.settings.timeout,
            )
        except requests.RequestException as exc:
            raise TransientError(f"EDGAR request failed: {type(exc).__name__}") from exc
        raise_for_status("EDGAR", response.status_code, response.headers, key)
        return response

    def fetch(self, unit: FetchUnit) -> RawCapture:
        cik = str(unit.params["cik"])
        kind = str(unit.params.get("kind") or "companyfacts")
        url = self._url(kind, cik)
        response = self._get(url, unit.name)
        return RawCapture(
            body=response.content,
            request_key=unit.name,
            transport="http",
            fetched_at=self._clock(),
            source_url=url,
            content_type=response.headers.get("Content-Type", "application/json"),
            status_code=response.status_code,
            headers={k: v for k, v in response.headers.items() if k.lower() != "set-cookie"},
            metadata={
                "cik": cik,
                "ticker": unit.params.get("ticker") or "",
                "country": unit.params.get("country") or "US",
            },
        )

    def _filing_url(self, cik: str, accession: str) -> str:
        return (
            f"{self.settings.base_url_www.rstrip('/')}/Archives/edgar/data/"
            f"{int(cik)}/{accession.replace('-', '')}/"
        )


def _padded_cik(company: CompanyRef) -> str:
    """SEC only knows filers by CIK; an ISIN-keyed ref is a caller error."""
    if company.scheme != "cik":
        raise ValueError(f"EDGAR needs a CIK CompanyRef, got scheme {company.scheme!r}")
    return company.padded


def capture_issuer(capture: RawCapture) -> tuple[str, InstrumentRef | None]:
    """A capture's padded CIK and its ticker hint (when the request named a ticker)."""
    cik = str(capture.metadata["cik"]).zfill(10)
    ticker = str(capture.metadata.get("ticker") or "").strip().upper()
    hint = (
        InstrumentRef("", "", "", ticker, str(capture.metadata.get("country") or "US"))
        if ticker
        else None
    )
    return cik, hint


def json_object(capture: RawCapture) -> dict[str, Any]:
    try:
        payload = json.loads(capture.body)
    except ValueError as exc:
        raise NormalizationError(f"{capture.request_key}: body is not JSON") from exc
    if not isinstance(payload, dict):
        raise NormalizationError(f"{capture.request_key}: response is not an object")
    return payload


class EdgarCompanyFacts(EdgarHttpSource, FinancialStatementsSource):
    provider: ClassVar[str] = "edgar"
    dataset: ClassVar[str] = "fundamentals.filings"
    taxonomies: ClassVar[frozenset[str]] = frozenset({"us-gaap", "ifrs-full", "dei"})

    # -- plan ---------------------------------------------------------------------

    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        return self._company_units(request, ("companyfacts", "submissions"))

    def changed_since(self, companies: Sequence[CompanyRef], since: datetime) -> frozenset[str]:
        """Filers with a statements filing accepted after ``since`` (one request each).

        Only ``statement_forms`` count: an 8-K, 6-K or Form 4 does not change the
        statements, so it never triggers a refetch on its own (its header is recorded
        with the next statements filing). A filer whose submissions cannot be read is
        reported as changed: a refetch is cheaper than a missed filing.
        """
        wanted = set(self.settings.statement_forms)
        changed: set[str] = set()
        for company in dict.fromkeys(companies):
            _padded_cik(company)
            try:
                body = self._get(self._url("submissions", company.padded), company.padded)
                recent = (json.loads(body.content).get("filings") or {}).get("recent") or {}
            except AuthRequired:
                raise
            except Exception:  # noqa: BLE001 - unreadable means "maybe changed"
                changed.add(company.padded)
                continue
            forms = recent.get("form") or []
            accepted = recent.get("acceptanceDateTime") or []
            if any(
                str(form or "") in wanted and (when := _accepted(raw)) is not None and when > since
                for form, raw in zip(forms, accepted, strict=False)
            ):
                changed.add(company.padded)
        return frozenset(changed)

    # -- normalize ----------------------------------------------------------------

    def normalize(self, capture: RawCapture) -> Sequence[FundamentalsRow]:
        payload = json_object(capture)
        cik, hint = capture_issuer(capture)
        if capture.request_key.startswith("submissions:"):
            return self._normalize_submissions(payload, cik, hint, capture.request_key)
        return self._normalize_companyfacts(payload, cik, hint, capture.request_key)

    def _normalize_submissions(
        self, payload: dict[str, Any], cik: str, hint: InstrumentRef | None, key: str
    ) -> Sequence[FundamentalsRow]:
        recent = (payload.get("filings") or {}).get("recent")
        if not isinstance(recent, dict):
            raise NormalizationError(f"{key}: response has no filings.recent block")
        issuer = EntityRef("cik", cik, "issuer", str(payload.get("name") or "") or None)
        wanted = set(self.settings.filing_forms)
        columns = ("accessionNumber", "form", "filingDate", "reportDate", "acceptanceDateTime")
        rows = zip(*(recent.get(name) or [] for name in columns), strict=False)
        records: dict[str, FundamentalFilingRecord] = {}
        for accession, form, filed, report, accepted in rows:
            form = str(form or "")
            filing_date = _date(filed)
            if not accession or form not in wanted or filing_date is None:
                continue
            records[str(accession)] = FundamentalFilingRecord(
                issuer=issuer,
                accession_number=str(accession),
                form_type=form,
                filing_date=filing_date,
                filing_url=self._filing_url(cik, str(accession)),
                period_end=_date(report),
                period_type=_form_period(form),  # type: ignore[arg-type]
                is_amendment=form.endswith("/A"),
                issuer_hint=hint,
                accepted_at=_accepted(accepted),
            )
        return [records[accession] for accession in sorted(records)]

    def _normalize_companyfacts(
        self, payload: dict[str, Any], cik: str, hint: InstrumentRef | None, key: str
    ) -> Sequence[FundamentalsRow]:
        facts = payload.get("facts")
        if not isinstance(facts, dict):
            raise NormalizationError(f"{key}: response has no facts object")
        issuer = EntityRef("cik", cik, "issuer", str(payload.get("entityName") or "") or None)
        wanted_tags = set(self.settings.tags)
        filings: dict[str, dict[str, Any]] = {}
        items: dict[tuple, LineItemRecord] = {}
        for taxonomy in self.settings.taxonomies:
            for tag, concept in sorted((facts.get(taxonomy) or {}).items()):
                if wanted_tags and tag not in wanted_tags:
                    continue
                for unit, observations in sorted(((concept or {}).get("units") or {}).items()):
                    for fact in observations or []:
                        accn, end = fact.get("accn"), _date(fact.get("end"))
                        value = _value(fact.get("val"))
                        filed = _date(fact.get("filed"))
                        if not accn or end is None or value is None or filed is None:
                            continue
                        start = _date(fact.get("start"))
                        if start is not None and start > end:
                            continue
                        filing = filings.setdefault(
                            accn,
                            {
                                "form": str(fact.get("form") or ""),
                                "filed": filed,
                                "fy": fact.get("fy"),
                                "fp": fact.get("fp"),
                                "end": end,
                            },
                        )
                        filing["end"] = max(filing["end"], end)
                        item_key = (accn, taxonomy, tag, unit, start, end)
                        items[item_key] = LineItemRecord(
                            issuer,
                            accn,
                            taxonomy,
                            tag,
                            end,
                            value,
                            unit,
                            period_start=start,
                            frame=fact.get("frame"),
                            issuer_hint=hint,
                        )
        records: list[FundamentalsRow] = []
        for accn in sorted(filings):
            f = filings[accn]
            fp = str(f["fp"]) if f["fp"] else None
            records.append(
                FundamentalFilingRecord(
                    issuer=issuer,
                    accession_number=accn,
                    form_type=f["form"],
                    filing_date=f["filed"],
                    period_end=f["end"],
                    period_type=_PERIOD.get(fp or "", "other"),  # type: ignore[arg-type]
                    fiscal_year=int(f["fy"]) if f["fy"] else None,
                    fiscal_period=fp,
                    is_amendment=f["form"].endswith("/A"),
                    issuer_hint=hint,
                    filing_url=self._filing_url(cik, accn),
                )
            )
        records += [items[k] for k in sorted(items, key=lambda k: tuple(map(str, k)))]
        return records


__all__ = [
    "FINANCIAL_FORMS",
    "STATEMENT_FORMS",
    "EdgarCompanyFacts",
    "EdgarHttpSource",
    "EdgarSettings",
    "capture_issuer",
    "json_object",
]
