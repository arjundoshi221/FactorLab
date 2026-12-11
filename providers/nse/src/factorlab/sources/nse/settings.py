"""NSE provider settings (configs/sources/nse.yaml; non-secret, ADR-0021)."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field

from factorlab.ingest.bindings import ProviderSettings


class NseSettings(ProviderSettings):
    """Where relayed bundles are read (VPS) and how the relay fetches (PC).

    ``relay_dir`` is the container path of the host's ``/var/lib/factorlab/app-data/nse-relay``.
    The HTTP fields are read only by the relay (``python -m factorlab.sources.nse.relay``);
    the engine sources never call NSE.
    """

    relay_dir: Path = Path("/app/data/nse-relay")
    base_url: str = "https://www.nseindia.com"
    archive_hosts: tuple[str, ...] = ("nsearchives.nseindia.in", "nsearchives.nseindia.com")
    equity_master_url: str = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    )
    requests_per_second: float = Field(default=1.0, gt=0, le=2)
    timeout: float = 30.0
    # Legacy (pre-Integrated-Filing) results older than this are not backfilled: earlier
    # filings are Indian GAAP, which the Ind-AS mapper does not read.
    min_period_end: str = "2016-04-01"
    # Documents one relay run downloads per symbol; a long backfill spreads over runs.
    max_documents_per_symbol: int = Field(default=40, ge=1)


__all__ = ["NseSettings"]
