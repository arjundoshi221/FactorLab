"""``fundamentals-in``: the relay work list (F-056, ADR-0021)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from factorlab.components.ingest_india.fundamentals import IN_PROFILE, wanted, write_wanted
from factorlab.fundamentals import CoverageMember, CoveragePolicy, CoverageReader
from factorlab.ingest.datasets.fundamentals import CompanyRef
from factorlab.sources.nse.relay_files import WANTED_FILE, Wanted

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
RELIANCE = "INE002A01018"
TCS = "INE467B01029"


class Coverage(CoverageReader):
    def members(self, policy: CoveragePolicy) -> list[CoverageMember]:
        return [
            CoverageMember("l1", None, "reliance", "IN", ("holding",)),
            CoverageMember("l2", None, "TCS", "IN", ("watchlist",)),
            CoverageMember("l3", None, "NEWCO", "IN", ("watchlist",)),
            CoverageMember("l4", None, "AAPL", "US", ("holding",)),
            CoverageMember("l5", None, "BAD/SYM", "IN", ("watchlist",)),
        ]


class Identifiers:
    def lookup(self, symbols: Sequence[str], *, country_code: str) -> dict[str, CompanyRef]:
        assert country_code == "IN"
        isins = {"RELIANCE": RELIANCE, "TCS": TCS}
        return {
            s: CompanyRef(isins[s], ticker=s, country_code="IN", scheme="isin")
            for s in symbols
            if s in isins
        }


class Store:
    def __init__(self) -> None:
        self.reliance = uuid4()

    def entities_for(self, alias_kind: str, values: Sequence[str]) -> dict[str, UUID]:
        assert alias_kind == "isin"
        return {RELIANCE: self.reliance} if RELIANCE in values else {}

    def accessions_for(self, entity_ids: Sequence[UUID]) -> dict[UUID, set[str]]:
        return {self.reliance: {"NSE:INTEGRATED_FILING_1", "NSE:FIN_2", "0000320193-24-1"}}


def test_profile() -> None:
    assert (IN_PROFILE.market, IN_PROFILE.alias_kind, IN_PROFILE.service) == (
        "IND",
        "isin",
        "fundamentals-in",
    )


def test_wanted_lists_india_symbols_with_their_stored_documents(tmp_path) -> None:
    work = wanted(Coverage(), CoveragePolicy(("holding",)), Identifiers(), Store(), now=NOW)
    by_symbol = {w.symbol: w for w in work.symbols}
    assert sorted(by_symbol) == ["NEWCO", "RELIANCE", "TCS"]  # US and unsafe symbols dropped
    assert by_symbol["RELIANCE"].isin == RELIANCE
    assert by_symbol["RELIANCE"].known == {"INTEGRATED_FILING_1", "FIN_2"}
    assert by_symbol["TCS"].known == frozenset()  # mapped, nothing stored yet
    assert by_symbol["NEWCO"].isin is None  # not in the master yet: the relay still asks
    path = write_wanted(tmp_path, work)
    assert path == tmp_path / WANTED_FILE
    assert Wanted.from_json(path.read_bytes()) == work
    assert json.loads(path.read_text(encoding="utf-8"))["format"].startswith("factorlab-nse")


def test_the_shipped_bindings_drive_statements_and_every_company_dataset() -> None:
    from factorlab.components.ingest_india.providers import PROVIDERS
    from factorlab.ingest.bindings import load_bindings
    from factorlab.orchestration import fundamentals as cycle

    bindings = load_bindings().bindings
    assert cycle.primary_binding(bindings, IN_PROFILE).provider == "nse"
    extras = cycle.earnings_bindings(bindings, PROVIDERS, IN_PROFILE)
    assert {(b.dataset, b.provider) for b in extras} == {
        ("fundamentals.earnings_events", "nse"),
        ("fundamentals.shareholding", "nse"),
        ("ref.corporate_actions", "nse"),
    }
