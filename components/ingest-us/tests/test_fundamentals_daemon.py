"""fundamentals-us cycle (F-052): coverage -> CIKs -> due filers -> fetch -> standardize.

Every collaborator is an ABC fake, which is also the proof that the cycle depends only
on the capability classes (ADR-0019), never on EDGAR.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest

from factorlab.components.ingest_us import fundamentals as job
from factorlab.fundamentals import (
    CoverageMember,
    CoveragePolicy,
    CoverageReader,
    ReportedFact,
    UsGaapMapper,
)
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    FinancialStatementsSource,
    IssuerIdentifierSource,
)

POLICY = CoveragePolicy(("holding", "watchlist"))
AAPL, MSFT = "0000320193", "0000789019"
E_AAPL, E_MSFT = uuid4(), uuid4()


def at(y, m, d):
    return datetime(y, m, d, 21, tzinfo=UTC)


class Coverage(CoverageReader):
    def members(self, policy):
        return [
            CoverageMember("l1", None, "AAPL", "US", ("holding",)),
            CoverageMember("l2", None, "MSFT", "US", ("watchlist",)),
            CoverageMember("l3", None, "ZZZZ", "US", ("watchlist",)),
            CoverageMember("l4", None, "TCS", "IN", ("watchlist",)),
        ]


class Identifiers(IssuerIdentifierSource):
    provider = "fake"

    def lookup(self, symbols, *, country_code="US"):
        known = {"AAPL": CompanyRef("320193", "AAPL"), "MSFT": CompanyRef("789019", "MSFT")}
        return {s: known[s] for s in symbols if s in known}


class Statements(FinancialStatementsSource):
    provider = "fake"
    taxonomies = frozenset({"us-gaap"})

    def __init__(self, changed=frozenset()):
        self.changed = changed
        self.asked: list[tuple[tuple[str, ...], datetime]] = []

    def plan(self, request):
        return ()

    def fetch(self, unit):
        raise NotImplementedError

    def normalize(self, capture):
        return ()

    def changed_since(self, companies, since):
        self.asked.append((tuple(c.padded for c in companies), since))
        return frozenset(self.changed)


@dataclass
class Summary:
    status: str = "success"
    rows_written: int = 3


class Store:
    def __init__(self, stored=(), latest=None, facts=None):
        self.stored = {AAPL: E_AAPL, MSFT: E_MSFT}
        self.present = set(stored)  # CIKs whose filings exist before the run
        self.latest = latest or {}
        self.facts = facts or {}
        self.written: dict[UUID, list] = {}
        self.computations: list[tuple[str, dict]] = []

    def entities_for(self, alias_kind, values):
        assert alias_kind == "cik"
        return {v: self.stored[v] for v in values if v in self.present}

    def latest_acceptance(self, entity_ids):
        return {e: self.latest[e] for e in entity_ids if e in self.latest}

    def reported_facts(self, entity_id):
        return self.facts.get(entity_id, [])

    def last_standardized(self, entity_id, *, mapping="us-gaap-1"):
        rows = self.written.get(entity_id)
        return max(r.as_of for r in rows) if rows else None

    def write_standardized(self, entity_id, facts, *, mapping="us-gaap-1"):
        self.written.setdefault(entity_id, []).extend(facts)
        return len(facts)

    def start_computation(self, *, dataset, code_version, parameters):
        self.computations.append(("running", parameters))
        return uuid4()

    def finish_computation(self, *, input_rows, rows, status, error=None):
        self.computations.append((status, {"rows": rows, "input_rows": input_rows}))


def revenue(entity, start, end, value, accepted, filing="f1"):
    return ReportedFact(
        entity=str(entity),
        filing=str(uuid5(NAMESPACE_URL, filing)),
        accepted_at=accepted,
        tag="us-gaap:Revenues",
        period_start=start,
        period_end=end,
        value=Decimal(value),
        unit="USD",
    )


def run(store, source, fetched):
    def fetch(request):
        fetched.append(request)
        # The sink attaches the CIK alias for newly fetched filers.
        store.present |= {c.padded for c in request.companies}
        return Summary()

    return job.run_once(
        store=store,
        coverage=Coverage(),
        policy=POLICY,
        identifiers=Identifiers(),
        source=source,
        fetch=fetch,
        mapper=UsGaapMapper(),
    )


def test_first_run_fetches_every_mapped_us_member_and_standardizes():
    facts = {E_AAPL: [revenue(E_AAPL, date(2025, 1, 1), date(2025, 3, 31), 10, at(2025, 5, 1))]}
    store, source, fetched = Store(facts=facts), Statements(), []
    summary = run(store, source, fetched)
    assert [c.padded for c in fetched[0].companies] == [AAPL, MSFT]
    assert [c.ticker for c in fetched[0].companies] == ["AAPL", "MSFT"]
    assert summary["unmapped"] == ["ZZZZ"]  # TCS is not a US member
    assert source.asked == []  # nothing stored yet: no changed_since calls
    assert summary["standardized"]["entities"] == 2
    assert {f.metric for f in store.written[E_AAPL]} >= {"revenue"}
    assert [s for s, _ in store.computations] == ["running", "success"]


def test_later_runs_refetch_only_changed_filers_and_write_only_new_knowledge():
    old = at(2025, 5, 1)
    facts = {E_AAPL: [revenue(E_AAPL, date(2025, 1, 1), date(2025, 3, 31), 10, old)]}
    store = Store(stored={AAPL, MSFT}, latest={E_AAPL: old, E_MSFT: at(2025, 4, 1)}, facts=facts)
    source, fetched = Statements(changed=frozenset({AAPL})), []
    run(store, source, fetched)
    # Each filer is asked about its own newest stored filing, never a shared one.
    assert sorted(source.asked) == [((AAPL,), old), ((MSFT,), at(2025, 4, 1))]
    assert [c.padded for c in fetched[0].companies] == [AAPL]
    first = len(store.written[E_AAPL])
    # Same facts again: the next run finds no new knowledge to write.
    run(store, Statements(changed=frozenset({AAPL})), [])
    assert len(store.written[E_AAPL]) == first


def test_a_quiet_day_still_records_one_run():
    store = Store(stored={AAPL, MSFT}, latest={E_AAPL: at(2025, 5, 1), E_MSFT: at(2025, 5, 1)})
    fetched = []
    summary = run(store, Statements(), fetched)
    assert fetched[0].companies == () and summary["fetched"] == 0


E_OTHER = uuid4()


class HeldCoverage(CoverageReader):
    def members(self, policy):
        return [
            # The held listing knows its entity; nothing links its CIK yet.
            CoverageMember("l1", str(E_AAPL), "AAPL", "US", ("holding",)),
            # Already linked: never relinked.
            CoverageMember("l2", str(E_MSFT), "MSFT", "US", ("holding",)),
        ]


class SplitCoverage(CoverageReader):
    def members(self, policy):
        # Two covered listings of one filer disagree: no anchor, nothing linked.
        return [
            CoverageMember("l1", str(E_AAPL), "AAPL", "US", ("holding",)),
            CoverageMember("l9", str(E_OTHER), "AAPL", "US", ("watchlist",)),
        ]


def test_covered_entity_anchors_a_new_filer_before_the_fetch():
    store, links, fetched = Store(stored={MSFT}), [], []

    def link(cik, entity):
        links.append((cik, entity))
        store.stored[cik] = entity
        store.present.add(cik)

    def fetch(request):
        fetched.append(request)
        return Summary()

    summary = job.run_once(
        store=store,
        coverage=HeldCoverage(),
        policy=POLICY,
        identifiers=Identifiers(),
        source=Statements(),
        fetch=fetch,
        mapper=UsGaapMapper(),
        link=link,
    )
    assert links == [(AAPL, E_AAPL)]
    assert summary["linked"] == [AAPL]
    # Linked but with no filings stored yet, so it is still fetched.
    assert [c.padded for c in fetched[0].companies] == [AAPL, MSFT]


def test_disagreeing_covered_listings_link_nothing():
    _, _, owners = job.plan_companies(SplitCoverage(), POLICY, Identifiers())
    assert owners == {}
    assert job.link_issuers(Store(), owners, lambda *_: pytest.fail("must not link")) == []


def test_standardize_failure_is_recorded_then_raised():
    class Broken(Store):
        def reported_facts(self, entity_id):
            raise RuntimeError("clickhouse went away")

    store = Broken()
    with pytest.raises(RuntimeError):
        run(store, Statements(), [])
    assert store.computations[-1][0] == "failed"


def test_primary_binding_is_required_once():
    from factorlab.ingest.bindings import Binding

    shadow = Binding(dataset="fundamentals.filings", market="USA", provider="edgar", role="shadow")
    with pytest.raises(ValueError, match="exactly one primary"):
        job.primary_binding([shadow])
    primary = Binding(dataset="fundamentals.filings", market="USA", provider="edgar")
    assert job.primary_binding([shadow, primary]) is primary


def test_shipped_bindings_select_a_registered_statements_vendor():
    from factorlab.ingest.bindings import load_bindings
    from factorlab.ingest.registry import load_providers, source_for

    binding = job.primary_binding(load_bindings().bindings)
    load_providers([binding.provider])
    source = source_for(binding)
    assert isinstance(source, FinancialStatementsSource)
    assert isinstance(job.mapper_for_source(source), UsGaapMapper)
    assert isinstance(job.identifier_source_for(binding.provider), IssuerIdentifierSource)


def test_next_run_is_the_next_daily_slot():
    from datetime import time

    assert job.next_run(at(2026, 1, 5), time(3, 30)) == datetime(2026, 1, 6, 3, 30, tzinfo=UTC)


def test_earnings_are_collected_for_every_mapped_company_daily():
    store = Store(stored={AAPL, MSFT}, latest={E_AAPL: at(2025, 5, 1), E_MSFT: at(2025, 5, 1)})
    asked = []

    def earnings(request):
        asked.append([c.padded for c in request.companies])
        return {"fundamentals.earnings_events:finnhub": {"status": "success", "rows_written": 0}}

    summary = job.run_once(
        store=store,
        coverage=Coverage(),
        policy=POLICY,
        identifiers=Identifiers(),
        source=Statements(),
        fetch=lambda request: Summary(),
        mapper=UsGaapMapper(),
        earnings=earnings,
    )
    # Nothing was due for statements, but earnings cover the whole mapped list.
    assert summary["fetched"] == 0 and asked == [[AAPL, MSFT]]
    assert summary["earnings"]["fundamentals.earnings_events:finnhub"]["status"] == "success"


def test_one_failing_earnings_binding_does_not_stop_the_others(monkeypatch):
    from factorlab.ingest.bindings import Binding

    monkeypatch.setattr(
        job, "monitor_client", lambda service: type("M", (), {"error": lambda *a, **k: None})()
    )
    finnhub = Binding(dataset="fundamentals.earnings_events", market="USA", provider="finnhub")
    edgar = Binding(
        dataset="fundamentals.earnings_events", market="USA", provider="edgar", role="secondary"
    )

    def run(binding, request):
        if binding.provider == "finnhub":
            raise RuntimeError("boom")
        return Summary(rows_written=2)

    out = job.collect([finnhub, edgar], run)(job.CompanyRequest("USA", ()))  # pyright: ignore[reportPrivateImportUsage]
    assert out["fundamentals.earnings_events:finnhub"]["status"] == "failed"
    assert out["fundamentals.earnings_events:edgar"] == {"status": "success", "rows_written": 2}


def test_earnings_bindings_are_the_shipped_writing_ones():
    from factorlab.ingest.bindings import load_bindings

    chosen = job.earnings_bindings(load_bindings().bindings, ("edgar",))
    assert {b.pipeline for b in chosen} == {"fundamentals.earnings_events:edgar"}
    assert job.earnings_bindings(load_bindings().bindings, ("edgar",))[0].provider == "edgar"
