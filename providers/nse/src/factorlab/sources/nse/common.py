"""Shared by the NSE engine sources: reading relayed bundles, NSE dates, company refs."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from factorlab.ingest.datasets import Capabilities, FetchUnit, InstrumentRef
from factorlab.ingest.datasets.fundamentals import CompanyRef, CompanyRequest
from factorlab.ingest.errors import NormalizationError, PermanentError
from factorlab.ingest.provider import RawCapture
from factorlab.sources.nse.relay_files import (
    Bundle,
    BundleKind,
    latest_bundle,
    safe_symbol,
    symbols_with_bundles_after,
)
from factorlab.sources.nse.settings import NseSettings

IST = ZoneInfo("Asia/Kolkata")
_FORMATS = ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y")


def nse_datetime(value: Any) -> datetime | None:
    """``16-Jan-2025 20:20:54`` (IST, any month case) -> aware UTC; None when unparseable."""
    text = str(value or "").strip()
    if not text or text == "-":
        return None
    text = text[:3] + text[3:6].title() + text[6:] if len(text) > 6 and text[2] == "-" else text
    for fmt in _FORMATS:
        try:
            parsed = datetime.strptime(f"{text} +0530", f"{fmt} %z")  # NSE times are IST
        except ValueError:
            continue
        return parsed.astimezone(UTC)
    return None


def nse_date(value: Any) -> date | None:
    """An NSE date (``30-SEP-2026``, ``05-Jun-2026``) as written, no timezone shift."""
    text = str(value or "").strip()
    if not text or text == "-":
        return None
    text = text[:3] + text[3:6].title() + text[6:] if len(text) > 6 and text[2] == "-" else text
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(f"{text[:11]} +0000", f"{fmt} %z").date()
        except ValueError:
            continue
    return None


class RelayedSource:
    """An engine source that reads the newest relayed bundle instead of calling NSE.

    One fetch unit per company: ``<kind>:<ISIN>``, parameters ``isin`` and ``symbol``. A
    company the relay has not delivered yet fails its unit with ``PermanentError`` (it is
    retried next cycle, once the relay has run).
    """

    provider: ClassVar[str] = "nse"
    kind: ClassVar[BundleKind]
    capabilities: ClassVar[Capabilities] = Capabilities(markets=frozenset({"IND"}))
    settings_model: ClassVar[type[NseSettings]] = NseSettings

    def __init__(
        self,
        settings: NseSettings,
        *,
        instance: str = "nse",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.instance = instance
        self._clock = clock

    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        units: list[FetchUnit] = []
        for company in dict.fromkeys(request.companies):
            if company.scheme != "isin" or not company.ticker:
                raise ValueError(f"NSE needs an ISIN CompanyRef with its symbol, got {company}")
            units.append(
                FetchUnit(
                    f"{self.kind}:{company.padded}",
                    f"{self.instance}:{self.kind}",
                    params={"isin": company.padded, "symbol": safe_symbol(company.ticker)},
                )
            )
        return units

    def fetch(self, unit: FetchUnit) -> RawCapture:
        symbol, isin = str(unit.params["symbol"]), str(unit.params["isin"])
        path = latest_bundle(self.settings.relay_dir, symbol, self.kind)
        if path is None:
            raise PermanentError(f"no relayed {self.kind} bundle for {symbol} yet")
        body = path.read_bytes()
        return RawCapture(
            body=body,
            request_key=unit.name,
            transport="file",
            fetched_at=self._clock(),
            source_url=path.as_posix(),
            content_type="application/json",
            metadata={"isin": isin, "symbol": symbol},
        )

    def changed_since(self, companies: Sequence[CompanyRef], since: datetime) -> frozenset[str]:
        """ISINs whose newest bundle of this kind arrived after ``since`` (with documents)."""
        by_symbol = {safe_symbol(c.ticker): c.padded for c in companies if c.ticker}
        found = symbols_with_bundles_after(self.settings.relay_dir, by_symbol, self.kind, since)
        return frozenset(by_symbol[s] for s in found)


def read_bundle(capture: RawCapture) -> tuple[Bundle, str, InstrumentRef]:
    """A capture's bundle, the requested ISIN and the issuer hint (the ISIN's NSE listing;
    the exchange is named because a company's BSE listing shares the ISIN)."""
    try:
        bundle = Bundle.from_json(capture.body)
    except (ValueError, KeyError) as exc:
        raise NormalizationError(f"{capture.request_key}: not a relay bundle ({exc})") from exc
    isin = str(capture.metadata.get("isin") or bundle.isin or "").upper()
    if not isin:
        raise NormalizationError(f"{capture.request_key}: no ISIN")
    hint = InstrumentRef("", "", "NSE", bundle.symbol, "IN", isin=isin)
    return bundle, isin, hint


__all__ = ["IST", "RelayedSource", "nse_date", "nse_datetime", "read_bundle"]
