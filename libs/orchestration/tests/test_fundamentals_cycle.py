"""The market-neutral fundamentals cycle under a non-US profile (India, ISIN-keyed).

Proves nothing in ``factorlab.orchestration.fundamentals`` is US-only: the market,
coverage country, alias kind, id scheme, service and mapping version all come from the
profile and the mapper. Every collaborator is an ABC fake.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, ClassVar
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest

from factorlab.fundamentals import (
    CoverageMember,
    CoveragePolicy,
    CoverageReader,
    ReportedFact,
    UsGaapMapper,
)
from factorlab.ingest.bindings import Binding
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    CompanyRequest,
    FinancialStatementsSource,
    IssuerIdentifierSource,
)
from factorlab.orchestration import fundamentals as cycle

IN_PROFILE = cycle.FundamentalsMarket(
    market="IND",
    country_code="IN",
    alias_kind="isin",
    scheme="isin",
    service="fundamentals-in",
    default_after=time(14, 0),
)
POLICY = CoveragePolicy(("holding", "watchlist"))
TCS, INFY = "INE467B01029", "INE009A01021"
E_TCS, E_INFY = uuid4(), uuid4()


def at(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 12, tzinfo=UTC)


class Coverage(CoverageReader):
    def members(self, policy: CoveragePolicy) -> list[CoverageMember]:
        return [
            CoverageMember("l1", str(E_TCS), "TCS", "IN", ("holding",)),
            CoverageMember("l2", None, "INFY", "IN", ("watchlist",)),
            CoverageMember("l3", None, "NOPE", "IN", ("watchlist",)),
            CoverageMember("l4", None, "AAPL", "US", ("holding",)),  # other market
        ]


class Identifiers(IssuerIdentifierSource):
    provider: ClassVar[str] = "fake-in"

    def __init__(self) -> None:
        self.asked: list[str] = []

    def lookup(self, symbols, *, country_code="US"):  # pyright: ignore[reportIncompatibleMethodOverride, reportMissingParameterType]
        self.asked.append(country_code)
        known = {
            "TCS": CompanyRef(TCS.lower(), "TCS", "IN", "isin"),
            "INFY": CompanyRef(INFY, "INFY", "IN", "isin"),
        }
        return {s: known[s] for s in symbols if s in known}


class Statements(FinancialStatementsSource):
    provider: ClassVar[str] = "fake-in"
    taxonomies: ClassVar[frozenset[str]] = frozenset({"ind-as"})

    def __init__(self, changed: frozenset[str] = frozenset()) -> None:
        self.changed = changed
        self.asked: list[tuple[tuple[str, ...], datetime]] = []

    def plan(self, request):  # pyright: ignore[reportIncompatibleMethodOverride, reportMissingParameterType]
        return ()

    def fetch(self, unit):  # pyright: ignore[reportIncompatibleMethodOverride, reportMissingParameterType]
        raise NotImplementedError

    def normalize(self, capture):  # pyright: ignore[reportIncompatibleMethodOverride, reportMissingParameterType]
        return ()

    def changed_since(self, companies, since):  # pyright: ignore[reportIncompatibleMethodOverride, reportMissingParameterType]
        self.asked.append((tuple(c.padded for c in companies), since))
        return frozenset(self.changed)


class IndAsLikeMapper(UsGaapMapper):
    """Stands in for the Phase 3 Ind-AS mapper: same engine, its own version."""

    version: ClassVar[str] = "ind-as-test-1"


@dataclass
class Summary:
    status: str = "success"
    rows_written: int = 3


class Store:
    def __init__(self, present: set[str] | None = None, latest=None, facts=None) -> None:  # pyright: ignore[reportMissingParameterType]
        self.ids = {TCS: E_TCS, INFY: E_INFY}
        self.present = set(present or ())
        self.latest: dict[UUID, datetime] = latest or {}
        self.facts: dict[UUID, list[ReportedFact]] = facts or {}
        self.kinds: set[str] = set()
        self.mappings: set[str] = set()
        self.written: dict[UUID, list[Any]] = {}
        self.computations: list[tuple[str, dict[str, Any]]] = []

    def entities_for(self, alias_kind: str, values):  # pyright: ignore[reportMissingParameterType]
        self.kinds.add(alias_kind)
        return {v: self.ids[v] for v in values if v in self.present}

    def latest_acceptance(self, entity_ids):  # pyright: ignore[reportMissingParameterType]
        return {e: self.latest[e] for e in entity_ids if e in self.latest}

    def reported_facts(self, entity_id: UUID) -> list[ReportedFact]:
        return self.facts.get(entity_id, [])

    def last_standardized(self, entity_id: UUID, *, mapping: str = "") -> datetime | None:
        self.mappings.add(mapping)
        rows = self.written.get(entity_id)
        return max(r.as_of for r in rows) if rows else None

    def write_standardized(self, entity_id: UUID, facts, *, mapping: str = "") -> int:  # pyright: ignore[reportMissingParameterType]
        self.mappings.add(mapping)
        self.written.setdefault(entity_id, []).extend(facts)
        return len(facts)

    def start_computation(self, *, dataset: str, code_version: str, parameters: dict[str, Any]):
        self.computations.append(("running", parameters))
        return uuid4()

    def finish_computation(self, *, input_rows: int, rows: int, status: str, error=None):  # pyright: ignore[reportMissingParameterType]
        self.computations.append((status, {"rows": rows}))


def revenue(entity: UUID, value: int, accepted: datetime) -> ReportedFact:
    return ReportedFact(
        entity=str(entity),
        filing=str(uuid5(NAMESPACE_URL, f"BSE:{accepted.isoformat()}")),
        accepted_at=accepted,
        tag="us-gaap:Revenues",
        period_start=date(2025, 4, 1),
        period_end=date(2025, 6, 30),
        value=Decimal(value),
        unit="INR",
    )


def test_an_india_cycle_uses_only_its_profile():
    facts = {E_TCS: [revenue(E_TCS, 640, at(2025, 7, 10))]}
    store, source, identifiers = Store(facts=facts), Statements(), Identifiers()
    fetched: list[CompanyRequest] = []
    links: list[tuple[str, UUID]] = []
    earnings: list[CompanyRequest] = []

    def fetch(request: CompanyRequest) -> Summary:
        fetched.append(request)
        store.present |= {c.padded for c in request.companies}
        return Summary()

    def collector(request: CompanyRequest) -> dict[str, Any]:
        earnings.append(request)
        return {}

    summary = cycle.run_once(
        profile=IN_PROFILE,
        store=store,
        coverage=Coverage(),
        policy=POLICY,
        identifiers=identifiers,
        source=source,
        fetch=fetch,
        mapper=IndAsLikeMapper(),
        link=lambda key, entity: links.append((key, entity)),
        earnings=collector,
    )
    assert identifiers.asked == ["IN"]  # only Indian members are looked up
    assert store.kinds == {"isin"}
    [request] = fetched
    assert request.market == "IND"
    assert [c.padded for c in request.companies] == [INFY, TCS]  # upper-cased ISINs
    assert {(c.scheme, c.country_code) for c in request.companies} == {("isin", "IN")}
    assert summary["unmapped"] == ["NOPE"]
    assert links == [(TCS, E_TCS)]  # the held listing anchors its filer
    assert summary["mapping"] == "ind-as-test-1"  # the mapper's version, not us-gaap's
    assert store.mappings == {"ind-as-test-1"}
    assert {f.metric for f in store.written[E_TCS]} >= {"revenue"}
    assert earnings[0].market == "IND" and len(earnings[0].companies) == 2


def test_known_isin_filers_are_refetched_only_when_changed():
    old = at(2025, 7, 10)
    store = Store(present={TCS, INFY}, latest={E_TCS: old, E_INFY: at(2025, 7, 1)})
    source = Statements(changed=frozenset({TCS}))
    fetched: list[CompanyRequest] = []
    cycle.run_once(
        profile=IN_PROFILE,
        store=store,
        coverage=Coverage(),
        policy=POLICY,
        identifiers=Identifiers(),
        source=source,
        fetch=lambda r: fetched.append(r) or Summary(),  # pyright: ignore[reportUnknownLambdaType]
        mapper=IndAsLikeMapper(),
    )
    assert sorted(source.asked) == [((INFY,), at(2025, 7, 1)), ((TCS,), old)]
    assert [c.padded for c in fetched[0].companies] == [TCS]


def test_bindings_and_links_follow_the_profile_market():
    us = Binding(dataset="fundamentals.filings", market="USA", provider="edgar")
    india = Binding(dataset="fundamentals.filings", market="IND", provider="bse")
    assert cycle.primary_binding([us, india], IN_PROFILE) is india
    with pytest.raises(ValueError, match="fundamentals-in needs exactly one primary"):
        cycle.primary_binding([us], IN_PROFILE)
    events = Binding(dataset="fundamentals.earnings_events", market="IND", provider="bse")
    us_events = Binding(dataset="fundamentals.earnings_events", market="USA", provider="bse")
    assert cycle.earnings_bindings([events, us_events], ("bse",), IN_PROFILE) == [events]

    attached: list[dict[str, Any]] = []

    class References:
        def attach_alias(self, **kw: Any) -> None:
            attached.append(kw)

    class Sink:
        references = References()

    sink = Sink()
    cycle.link_alias(sink, "bse", IN_PROFILE, TCS, E_TCS)
    assert attached[0]["alias_kind"] == "isin" and attached[0]["scope_country"] == "IN"


def test_a_failing_collector_binding_reports_under_the_profile_service():
    reported: list[str] = []

    def monitor(service: str) -> Any:
        reported.append(service)
        return type("M", (), {"error": lambda *a, **k: None})()

    events = Binding(dataset="fundamentals.earnings_events", market="IND", provider="bse")

    def run(binding: Binding, request: CompanyRequest) -> Any:
        raise RuntimeError("boom")

    out = cycle.collect([events], run, IN_PROFILE, monitor=monitor)(CompanyRequest("IND", ()))
    assert out[events.pipeline]["status"] == "failed"
    assert reported == ["fundamentals-in"]
