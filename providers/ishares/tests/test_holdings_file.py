"""A relayed holdings file on local disk reads exactly like the HTTP download."""

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from factorlab.ingest.datasets import ReferenceRequest
from factorlab.ingest.errors import NormalizationError, PermanentError, TransientError
from factorlab.ingest.provider import RawCapture
from factorlab.sources.ishares.sources import (
    HoldingsFund,
    IsharesSectors,
    IsharesSettings,
    IsharesUniverse,
    parse_holdings,
)

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://www.ishares.com/us/products/239714/ishares-russell-3000-etf/latest-holdings.csv"
NOW = datetime(2026, 10, 21, 14, tzinfo=UTC)


def capture_body() -> bytes:
    raw = json.loads((FIXTURES / "ref.universe_membership/iwv_holdings.capture.json").read_text())
    return base64.b64decode(raw["body_b64"])


def adapter(cls, path: str):
    fund = HoldingsFund(url=URL, path=path, minimum_constituents=10)
    return cls(IsharesSettings(funds={"r3k_iwv": fund}), clock=lambda: NOW)


def fetch(source):
    (unit,) = source.plan(ReferenceRequest(market="USA"))
    return source.fetch(unit)


def test_relayed_file_matches_the_http_download(tmp_path):
    held = tmp_path / "iwv-holdings.csv"
    held.write_bytes(capture_body())
    universe = adapter(IsharesUniverse, str(held))
    capture = fetch(universe)
    assert capture.transport == "file"
    assert capture.source_url == URL  # provenance is the iShares file, not the relay
    expected = json.loads(
        (FIXTURES / "ref.universe_membership/iwv_holdings.expected.json").read_text()
    )
    assert len(universe.normalize(capture)) == len(expected)
    sectors = adapter(IsharesSectors, str(held))
    assert {r.sector_id for r in sectors.normalize(fetch(sectors))} >= {"10", "45"}


def test_missing_relay_is_transient_and_relative_paths_are_refused(tmp_path):
    with pytest.raises(TransientError, match="has not been relayed"):
        fetch(adapter(IsharesUniverse, str(tmp_path / "absent.csv")))
    with pytest.raises(PermanentError, match="must be absolute"):
        fetch(adapter(IsharesUniverse, "iwv-holdings.csv"))


def holdings(*rows: str) -> RawCapture:
    body = "\n".join(
        [
            "iShares Micro-Cap ETF",
            'Fund Holdings as of,"Oct 20, 2026"',
            "Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Exchange",
            *rows,
        ]
    )
    return RawCapture(
        body=body.encode(),
        request_key="holdings:iwc",
        transport="file",
        fetched_at=NOW,
        source_url=URL,
        metadata={
            "universe": "iwc",
            "max_age_days": 7,
            "exchanges": ["NASDAQ"],
            "minimum_constituents": 1,
        },
    )


def test_a_repeated_ticker_keeps_the_larger_holding():
    _, rows = parse_holdings(
        holdings(
            '"NTRB","NUTRIBAND INC SERIES A","Health Care","Equity","0.02","0.00","NASDAQ"',
            '"NTRB","NUTRIBAND INC","Health Care","Equity","71,195.76","0.01","NASDAQ"',
        )
    )
    assert [(r["Ticker"], r["Name"]) for r in rows] == [("NTRB", "NUTRIBAND INC")]


def test_a_repeated_ticker_of_equal_size_is_ambiguous():
    line = '"NTRB","NUTRIBAND INC","Health Care","Equity","10.00","0.01","NASDAQ"'
    with pytest.raises(NormalizationError, match="listed twice"):
        parse_holdings(holdings(line, line))
