"""The PC side of the NSE relay: fetch from NSE, write bundles (ADR-0021).

NSE refuses the VPS but serves a residential connection, so this module runs on the
owner's PC (``deploy/nse-relay.ps1`` calls it from the repository's virtualenv)::

    python -m factorlab.sources.nse.relay --wanted wanted.json --out <dir>

For each symbol in ``wanted.json`` it writes one bundle per dataset kind under
``<dir>/inbox/<SYMBOL>/<kind>/`` and refreshes ``<dir>/equity_master.csv``; the script
then uploads ``<dir>`` to the VPS relay directory. Only XBRL documents not in the
symbol's ``known`` set are downloaded (at most ``max_documents_per_symbol`` per run,
newest first), so a backfill spreads over runs and a daily run is a handful of requests.

A symbol that fails is logged and skipped; the others still ship. Exit status 1 when any
symbol failed, 0 otherwise.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import requests

from factorlab.ingest.bindings import provider_settings_data
from factorlab.sources.nse.relay_files import (
    MASTER_FILE,
    Bundle,
    BundleKind,
    Wanted,
    WantedSymbol,
    bundle_dir,
    document_key,
    rows,
    write_atomic,
)
from factorlab.sources.nse.settings import NseSettings
from factorlab.sources.nse.statements_source import INTEGRATED_FINANCIALS, listing_rows

log = logging.getLogger("factorlab.sources.nse.relay")


class RelayError(RuntimeError):
    """NSE refused or returned something unusable."""


class NseClient:
    """A throttled NSE session: browser headers, one request per ``1/requests_per_second``."""

    def __init__(
        self,
        settings: NseSettings,
        *,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self._sleep, self._monotonic = sleep, monotonic
        self._last = float("-inf")

    def _pace(self) -> None:
        wait = 1.0 / self.settings.requests_per_second - (self._monotonic() - self._last)
        if wait > 0:
            self._sleep(wait)
        self._last = self._monotonic()

    def _get(self, url: str, *, accept: str) -> requests.Response:
        self._pace()
        headers = {
            "User-Agent": self.settings.user_agent,
            "Referer": f"{self.settings.base_url.rstrip('/')}/",
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            response = self.session.get(url, headers=headers, timeout=self.settings.timeout)
        except requests.RequestException as exc:
            raise RelayError(f"{urlsplit(url).path}: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise RelayError(f"{urlsplit(url).path}: HTTP {response.status_code}")
        return response

    def api(self, path: str, **params: str) -> Any:
        query = "&".join(f"{k}={quote(v, safe='')}" for k, v in params.items())
        url = f"{self.settings.base_url.rstrip('/')}/api/{path}?{query}"
        response = self._get(url, accept="application/json, text/plain, */*")
        try:
            return response.json()
        except ValueError as exc:
            raise RelayError(f"/api/{path}: not JSON") from exc

    def paged(self, path: str, **params: str) -> dict[str, Any]:
        """Every page of a ``{data, totalCount}`` listing, merged into one response."""
        first = self.api(path, size="100", **params)
        data, total = list(rows(first)), int((first or {}).get("totalCount") or 0)
        page = 1
        while len(data) < total and page < 50:
            page += 1
            more = rows(self.api(path, size="100", page=str(page), **params))
            if not more:
                break
            data += more
        return {"data": data, "totalCount": total}

    def document(self, url: str) -> str:
        host = urlsplit(url).hostname or ""
        if urlsplit(url).scheme != "https" or host not in self.settings.archive_hosts:
            raise RelayError(f"refusing a document outside the NSE archive: {host}")
        return self._get(url, accept="application/xml, text/xml, */*").text

    def equity_master(self) -> str:
        return self._get(self.settings.equity_master_url, accept="text/csv, */*").text


def _new_documents(
    listing: Sequence[Mapping[str, Any]], known: frozenset[str], since: date, limit: int
) -> list[str]:
    """Documents not stored yet, for periods from ``since`` on, newest first."""
    fresh = [
        r
        for r in listing
        if document_key(r["url"]) not in known and (r["period_end"] or date.max) >= since
    ]
    fresh.sort(key=lambda r: r["accepted_at"] or datetime.min.replace(tzinfo=UTC), reverse=True)
    return list(dict.fromkeys(r["url"] for r in fresh))[:limit]


def fetch_symbol(
    client: NseClient, wanted: WantedSymbol, now: datetime
) -> dict[BundleKind, Bundle]:
    """All four bundles for one symbol (one failing listing fails the symbol)."""
    symbol, settings = wanted.symbol, client.settings
    common = {"index": "equities", "symbol": symbol}
    integrated = client.paged("integrated-filing-results", type=INTEGRATED_FINANCIALS, **common)
    legacy = client.api("corporates-financial-results", period="Quarterly", **common)
    responses = {"integrated": integrated, "legacy": legacy}
    since = date.fromisoformat(settings.min_period_end)
    wanted_docs = _new_documents(
        listing_rows(responses), wanted.known, since, settings.max_documents_per_symbol
    )
    documents: dict[str, str] = {}
    for url in wanted_docs:
        try:
            documents[url] = client.document(url)
        except RelayError as exc:
            log.warning("%s: skipped %s (%s)", symbol, document_key(url), exc)
    isin = wanted.isin
    out: dict[BundleKind, Bundle] = {
        "results": Bundle(symbol, "results", now, responses, documents, isin),
        "shareholding": Bundle(
            symbol,
            "shareholding",
            now,
            {"master": client.api("corporate-share-holdings-master", **common)},
            {},
            isin,
        ),
        "corporate_actions": Bundle(
            symbol,
            "corporate_actions",
            now,
            {"actions": client.api("corporates-corporateActions", **common)},
            {},
            isin,
        ),
        "board_meetings": Bundle(
            symbol,
            "board_meetings",
            now,
            {"meetings": client.api("corporate-board-meetings", **common)},
            {},
            isin,
        ),
    }
    return out


def run(
    wanted: Wanted,
    out: Path,
    client: NseClient,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    master = client.equity_master()
    if "SYMBOL" not in master[:200].upper():
        raise RelayError("equity master has no SYMBOL header")
    write_atomic(out / MASTER_FILE, master.encode())
    failed: dict[str, str] = {}
    shipped: dict[str, int] = {}
    for item in wanted.symbols:
        now = clock().replace(microsecond=0)
        try:
            bundles = fetch_symbol(client, item, now)
        except RelayError as exc:
            log.error("%s failed: %s", item.symbol, exc)
            failed[item.symbol] = str(exc)
            continue
        for kind, bundle in bundles.items():
            write_atomic(bundle_dir(out, item.symbol, kind) / bundle.file_name(), bundle.to_json())
        shipped[item.symbol] = len(bundles["results"].documents)
        log.info("%s: %d new documents", item.symbol, shipped[item.symbol])
    return {"symbols": len(wanted.symbols), "documents": shipped, "failed": failed}


def main(argv: Sequence[str] | None = None) -> int:
    """0: every symbol relayed; 1: some symbols failed (the rest are written); 2: nothing."""
    parser = argparse.ArgumentParser(
        prog="nse-relay", description="Relay NSE filings for the wanted symbols (ADR-0021)."
    )
    parser.add_argument("--wanted", type=Path, required=True, help="wanted.json from the VPS")
    parser.add_argument("--out", type=Path, required=True, help="directory to write bundles to")
    parser.add_argument("--only", help="comma-separated symbols to relay (default: all wanted)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = NseSettings.model_validate(provider_settings_data("nse"))
    wanted = Wanted.from_json(args.wanted.read_bytes())
    if args.only:
        keep = {s.strip().upper() for s in args.only.split(",")}
        wanted = Wanted(wanted.generated_at, tuple(s for s in wanted.symbols if s.symbol in keep))
    try:
        summary = run(wanted, args.out, NseClient(settings))
    except RelayError as exc:
        log.error("relay failed: %s", exc)
        return 2
    log.info("relay summary: %s", summary)
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["NseClient", "RelayError", "fetch_symbol", "main", "run"]
