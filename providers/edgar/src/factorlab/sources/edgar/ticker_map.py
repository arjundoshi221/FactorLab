"""SEC ticker -> CIK map as an :class:`IssuerIdentifierSource` (F-052, ADR-0019).

Reads ``www.sec.gov/files/company_tickers_exchange.json`` (current tickers only, with the
listing exchange) once per instance. The fundamentals planner turns coverage tickers into
``CompanyRef``s with it; the fundamentals sink records the ``cik`` alias on the issuer
entity the first time it writes for that company.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any, ClassVar

import requests

from factorlab.core.secrets import get_secret
from factorlab.ingest.datasets.fundamentals import CompanyRef, IssuerIdentifierSource
from factorlab.ingest.errors import AuthRequired, NormalizationError, TransientError
from factorlab.ingest.ratelimit import SlidingWindowLimiter
from factorlab.ingest.transport import raise_for_status
from factorlab.sources.edgar.fundamentals_source import EdgarSettings

TICKER_EXCHANGE_PATH = "/files/company_tickers_exchange.json"


def parse_ticker_map(body: bytes) -> dict[str, CompanyRef]:
    """``company_tickers_exchange.json`` body -> ticker -> CompanyRef (pure).

    SEC writes class shares with a dash (``BRK-B``); a dotted alias (``BRK.B``) is added
    so either spelling resolves. The first row for a ticker wins.
    """
    try:
        payload = json.loads(body)
        fields: list[str] = list(payload["fields"])
        rows: list[list[Any]] = list(payload["data"])
    except (ValueError, KeyError, TypeError) as exc:
        raise NormalizationError("company_tickers_exchange.json has no fields/data") from exc
    try:
        cik_at, ticker_at = fields.index("cik"), fields.index("ticker")
    except ValueError as exc:
        raise NormalizationError("company_tickers_exchange.json lacks cik/ticker") from exc
    out: dict[str, CompanyRef] = {}
    for row in rows:
        try:
            cik, ticker = str(int(row[cik_at])), str(row[ticker_at] or "").strip().upper()
        except (IndexError, TypeError, ValueError):
            continue
        if not ticker:
            continue
        for spelling in dict.fromkeys((ticker, ticker.replace("-", "."))):
            out.setdefault(spelling, CompanyRef(id=cik, ticker=ticker, scheme="cik"))
    return out


class EdgarTickerMap(IssuerIdentifierSource):
    provider: ClassVar[str] = "edgar"

    def __init__(
        self,
        settings: EdgarSettings | None = None,
        *,
        session: requests.Session | None = None,
        secret: Callable[[str, str], str | None] = get_secret,
    ) -> None:
        self.settings = settings or EdgarSettings()
        self.session = session or requests.Session()
        self.limiter = SlidingWindowLimiter([(1.0, self.settings.requests_per_second)])
        self._secret = secret
        self._map: dict[str, CompanyRef] | None = None

    def _load(self) -> dict[str, CompanyRef]:
        if self._map is not None:
            return self._map
        agent = (self._secret(self.settings.user_agent_env, "") or "").strip()
        if not agent:
            raise AuthRequired(f"{self.settings.user_agent_env} is missing; SEC requires one")
        url = f"{self.settings.base_url_www.rstrip('/')}{TICKER_EXCHANGE_PATH}"
        self.limiter.acquire()
        try:
            response = self.session.get(
                url, headers={"User-Agent": agent}, timeout=self.settings.timeout
            )
        except requests.RequestException as exc:
            raise TransientError(f"EDGAR request failed: {type(exc).__name__}") from exc
        raise_for_status("EDGAR", response.status_code, response.headers, "ticker-map")
        self._map = parse_ticker_map(response.content)
        return self._map

    def lookup(
        self, symbols: Sequence[str], *, country_code: str = "US"
    ) -> Mapping[str, CompanyRef]:
        if country_code != "US":
            return {}
        known = self._load()
        return {
            symbol.upper(): known[symbol.upper()]
            for symbol in symbols
            if symbol and symbol.upper() in known
        }


__all__ = ["EdgarTickerMap", "parse_ticker_map"]
