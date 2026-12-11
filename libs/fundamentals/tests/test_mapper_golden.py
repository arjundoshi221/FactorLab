"""Golden output of ``UsGaapMapper`` on the EDGAR AAPL fixture (F-052, India Phase 1).

The facts are the line items ``EdgarCompanyFacts`` normalizes from the recorded AAPL
companyfacts capture (``providers/edgar/tests/fixtures``), read from their checked-in
expected records so this library test needs no provider import. The snapshot was taken
before ``YamlConceptMapper`` was extracted; any change to the US standardized output, the
point-in-time history included, fails here. Regenerate only with a mapping version bump:
``python libs/fundamentals/tests/test_mapper_golden.py --write``.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from factorlab.fundamentals import ReportedFact, UsGaapMapper, standardize_history

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
EDGAR = ROOT / "providers/edgar/tests/fixtures/fundamentals.filings/aapl_companyfacts.expected.json"
GOLDEN = HERE / "fixtures" / "aapl_us_gaap_golden.json"
ENTITY = "00000000-0000-0000-0000-000000320193"


def aapl_facts() -> list[ReportedFact]:
    records = json.loads(EDGAR.read_text(encoding="utf-8"))
    # companyfacts carries no acceptance time: stamp each filing at its filing date.
    filed = {
        r["accession_number"]: datetime.combine(date.fromisoformat(r["filing_date"]), time(), UTC)
        for r in records
        if r["_type"] == "FundamentalFilingRecord"
    }
    return [
        ReportedFact(
            entity=ENTITY,
            filing=r["accession_number"],
            accepted_at=filed[r["accession_number"]],
            tag=f"{r['taxonomy']}:{r['tag']}",
            period_start=date.fromisoformat(r["period_start"]) if r["period_start"] else None,
            period_end=date.fromisoformat(r["period_end"]),
            value=Decimal(r["value"]),
            unit=r["unit"],
        )
        for r in records
        if r["_type"] == "LineItemRecord"
    ]


def _plain(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, tuple):
        return [_plain(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def snapshot() -> dict[str, Any]:
    facts = aapl_facts()
    mapper = UsGaapMapper()
    rows = [
        {name: _plain(getattr(f, name)) for name in type(f).__dataclass_fields__}
        for f in standardize_history(facts, mapper)
    ]
    return {"version": mapper.version, "facts": len(facts), "history": rows}


def test_aapl_standardized_history_is_unchanged():
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert expected["facts"] == 5 and expected["history"], "fixture must exercise the mapper"
    assert snapshot() == expected


if __name__ == "__main__" and "--write" in sys.argv:
    GOLDEN.parent.mkdir(exist_ok=True)
    GOLDEN.write_bytes((json.dumps(snapshot(), indent=1) + "\n").encode())
