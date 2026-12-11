"""Files exchanged between the PC relay and the VPS sources (ADR-0021).

NSE serves a residential connection but refuses the VPS, so fetching and storing happen on
different machines and meet in one directory (``NseSettings.relay_dir``, the host's
``/var/lib/factorlab/app-data/nse-relay``):

``wanted.json``
    Written by ``fundamentals-in`` each cycle: the India coverage symbols and, per symbol,
    the XBRL documents already stored (``known``), so the relay downloads only new ones.
``equity_master.csv``
    NSE's ``EQUITY_L.csv`` (symbol, ISIN, ...), refreshed by every relay run; read by
    :class:`~factorlab.sources.nse.symbol_map.NseSymbolMap`.
``inbox/<SYMBOL>/<kind>/<YYYYMMDDTHHMMSSZ>.json``
    One immutable bundle per symbol, dataset kind and relay run: the NSE JSON responses
    as received plus the documents (XBRL) they link to. A bundle is uploaded under a
    temporary name and renamed into place, so a reader never sees a partial file.

Pure helpers only: reading and writing JSON, naming and finding bundles.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

BUNDLE_FORMAT = "factorlab-nse-relay/1"
WANTED_FORMAT = "factorlab-nse-wanted/1"
WANTED_FILE = "wanted.json"
MASTER_FILE = "equity_master.csv"
INBOX = "inbox"
BundleKind = Literal["results", "shareholding", "corporate_actions", "board_meetings"]
KINDS: tuple[BundleKind, ...] = ("results", "shareholding", "corporate_actions", "board_meetings")
_STAMP = "%Y%m%dT%H%M%SZ"
_SYMBOL = re.compile(r"^[A-Z0-9&\-_.]{1,20}$")


def safe_symbol(symbol: str) -> str:
    """An NSE symbol usable as a path segment (``M&M``, ``BAJAJ-AUTO``); else ValueError."""
    value = symbol.strip().upper()
    if not _SYMBOL.match(value) or value in {".", ".."}:
        raise ValueError(f"not an NSE symbol: {symbol!r}")
    return value


def document_key(url: str) -> str:
    """A document's stable id: its file name without extension (``INTEGRATED_FILING_...``)."""
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name else name


@dataclass(frozen=True, slots=True)
class WantedSymbol:
    symbol: str
    isin: str | None = None
    known: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Wanted:
    generated_at: datetime
    symbols: tuple[WantedSymbol, ...]

    def to_json(self) -> bytes:
        payload = {
            "format": WANTED_FORMAT,
            "generated_at": self.generated_at.astimezone(UTC).isoformat(),
            "symbols": [
                {"symbol": s.symbol, "isin": s.isin, "known": sorted(s.known)}
                for s in sorted(self.symbols, key=lambda s: s.symbol)
            ],
        }
        return json.dumps(payload, indent=1).encode()

    @classmethod
    def from_json(cls, body: bytes) -> Wanted:
        data = json.loads(body)
        if data.get("format") != WANTED_FORMAT:
            raise ValueError(f"wanted file format is {data.get('format')!r}")
        symbols = tuple(
            WantedSymbol(
                safe_symbol(str(item["symbol"])),
                str(item["isin"]).upper() if item.get("isin") else None,
                frozenset(str(k) for k in item.get("known") or ()),
            )
            for item in data.get("symbols") or ()
        )
        return cls(datetime.fromisoformat(data["generated_at"]), symbols)


@dataclass(frozen=True, slots=True)
class Bundle:
    """One relay run's responses for one symbol and dataset kind."""

    symbol: str
    kind: BundleKind
    fetched_at: datetime
    responses: Mapping[str, Any]  # endpoint name -> parsed JSON body
    documents: Mapping[str, str] = field(default_factory=dict)  # URL -> document text
    isin: str | None = None

    def to_json(self) -> bytes:
        payload = {
            "format": BUNDLE_FORMAT,
            "symbol": self.symbol,
            "isin": self.isin,
            "kind": self.kind,
            "fetched_at": self.fetched_at.astimezone(UTC).isoformat(),
            "responses": dict(self.responses),
            "documents": dict(sorted(self.documents.items())),
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=False).encode()

    @classmethod
    def from_json(cls, body: bytes) -> Bundle:
        data = json.loads(body)
        if data.get("format") != BUNDLE_FORMAT:
            raise ValueError(f"bundle format is {data.get('format')!r}")
        kind = str(data["kind"])
        if kind not in KINDS:
            raise ValueError(f"unknown bundle kind {kind!r}")
        fetched = datetime.fromisoformat(data["fetched_at"])
        if fetched.tzinfo is None:
            raise ValueError("bundle fetched_at must be timezone-aware")
        return cls(
            symbol=safe_symbol(str(data["symbol"])),
            kind=kind,  # type: ignore[arg-type]
            fetched_at=fetched.astimezone(UTC),
            responses=dict(data.get("responses") or {}),
            documents={str(k): str(v) for k, v in (data.get("documents") or {}).items()},
            isin=str(data["isin"]).upper() if data.get("isin") else None,
        )

    def file_name(self) -> str:
        return f"{self.fetched_at.astimezone(UTC).strftime(_STAMP)}.json"


def bundle_dir(relay_dir: Path, symbol: str, kind: BundleKind) -> Path:
    return relay_dir / INBOX / safe_symbol(symbol) / kind


def bundle_time(path: Path) -> datetime | None:
    try:
        return datetime.strptime(path.stem, _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def latest_bundle(relay_dir: Path, symbol: str, kind: BundleKind) -> Path | None:
    """The newest complete bundle file for a symbol and kind (temporary names are skipped)."""
    folder = bundle_dir(relay_dir, symbol, kind)
    if not folder.is_dir():
        return None
    dated = [(t, p) for p in folder.glob("*.json") if (t := bundle_time(p)) is not None]
    return max(dated)[1] if dated else None


def symbols_with_bundles_after(
    relay_dir: Path, symbols: Iterable[str], kind: BundleKind, since: datetime
) -> frozenset[str]:
    """Symbols whose newest ``kind`` bundle carries documents and is newer than ``since``."""
    found: set[str] = set()
    for symbol in symbols:
        path = latest_bundle(relay_dir, symbol, kind)
        when = bundle_time(path) if path else None
        if path is None or when is None or when <= since:
            continue
        if kind != "results" or Bundle.from_json(path.read_bytes()).documents:
            found.add(safe_symbol(symbol))
    return frozenset(found)


def write_atomic(path: Path, body: bytes) -> None:
    """Write ``body`` beside ``path`` and rename it in, so readers never see a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.part")
    tmp.write_bytes(body)
    tmp.replace(path)


def rows(response: Any) -> Sequence[Mapping[str, Any]]:
    """An NSE list response's rows: a bare list, or the ``data`` list of a paged object."""
    if isinstance(response, Mapping):
        response = response.get("data")
    if not isinstance(response, list):
        return []
    return [r for r in response if isinstance(r, Mapping)]


__all__ = [
    "BUNDLE_FORMAT",
    "INBOX",
    "KINDS",
    "MASTER_FILE",
    "WANTED_FILE",
    "WANTED_FORMAT",
    "Bundle",
    "BundleKind",
    "Wanted",
    "WantedSymbol",
    "bundle_dir",
    "bundle_time",
    "document_key",
    "latest_bundle",
    "rows",
    "safe_symbol",
    "symbols_with_bundles_after",
    "write_atomic",
]
