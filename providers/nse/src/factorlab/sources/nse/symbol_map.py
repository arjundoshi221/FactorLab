"""NSE symbol -> ISIN, from the relayed equity master (``EQUITY_L.csv``; ADR-0021).

The relay refreshes ``<relay_dir>/equity_master.csv`` on every run. Columns used:
``SYMBOL`` and ``ISIN NUMBER`` (NSE pads its headers with spaces). A symbol with no valid
ISIN in the file is left out, so the cycle reports it as unmapped.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import ClassVar

from factorlab.ingest.bindings import provider_settings_data
from factorlab.ingest.datasets.fundamentals import CompanyRef, IssuerIdentifierSource
from factorlab.sources.nse.relay_files import MASTER_FILE
from factorlab.sources.nse.settings import NseSettings


def read_master(text: str) -> dict[str, str]:
    """``EQUITY_L.csv`` text -> {SYMBOL: ISIN} (upper case, stripped)."""
    reader = csv.DictReader(io.StringIO(text))
    out: dict[str, str] = {}
    for row in reader:
        clean = {str(k or "").strip().upper(): str(v or "").strip() for k, v in row.items()}
        symbol, isin = clean.get("SYMBOL", "").upper(), clean.get("ISIN NUMBER", "").upper()
        if symbol and isin:
            out[symbol] = isin
    return out


class NseSymbolMap(IssuerIdentifierSource):
    provider: ClassVar[str] = "nse"

    def __init__(self, settings: NseSettings | None = None) -> None:
        self.settings = settings or NseSettings.model_validate(provider_settings_data("nse"))
        self._master: dict[str, str] | None = None

    @property
    def path(self) -> Path:
        return self.settings.relay_dir / MASTER_FILE

    def lookup(
        self, symbols: Sequence[str], *, country_code: str = "IN"
    ) -> Mapping[str, CompanyRef]:
        if country_code != "IN":
            return {}
        if self._master is None:
            text = self.path.read_text(encoding="utf-8-sig") if self.path.exists() else ""
            self._master = read_master(text)
        out: dict[str, CompanyRef] = {}
        for symbol in symbols:
            key = symbol.strip().upper()
            isin = self._master.get(key)
            if not isin:
                continue
            try:
                out[key] = CompanyRef(isin, key, country_code="IN", scheme="isin")
            except ValueError:
                continue
        return out


__all__ = ["NseSymbolMap", "read_master"]
