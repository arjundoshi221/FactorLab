"""The fundamentals cycle for any market: statements in, standardized history out (F-052).

One cycle, for one :class:`FundamentalsMarket` profile:

1. read the coverage list through a ``CoverageReader``;
2. map the profile's country's symbols to regulator ids (CIK, ISIN...) with the binding
   provider's ``IssuerIdentifierSource``;
3. fetch every filer never stored, plus stored filers whose ``changed_since`` reports a
   filing accepted after the newest one we hold, through the primary
   ``fundamentals.filings`` binding for the profile's market;
4. standardize the fetched entities with the vendor taxonomy's ``ConceptMapper`` and write
   only knowledge newer than the last standardized version (``rebuild``: all of it);
5. collect the per-company datasets for every mapped company through each writing
   binding of ``COMPANY_DATASETS``: earnings events and estimates (F-053), and the India
   shareholding pattern and corporate actions (F-056); one binding failing never blocks
   the others or the statements.

Each ingest component keeps its own ``main()`` (process, sink, schedule) and passes its
profile: ``fundamentals-us`` (``ingest-us``) is ``USA`` / ``US`` / ``cik``; an India
daemon is ``IND`` / ``IN`` / ``isin``. Nothing here names a provider (rule R4).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol
from uuid import UUID

# Installed with factorlab-clickhouse (through factorlab-storage); the cycle's store
# is ClickHouse in production, so its errors are an expected job failure.
from clickhouse_connect.driver.exceptions import ClickHouseError

from factorlab.core.logging import redact
from factorlab.fundamentals import (
    ConceptMapper,
    CoveragePolicy,
    CoverageReader,
    ReportedFact,
    StandardizedFact,
    mapper_for,
    standardize_history,
)
from factorlab.ingest.bindings import Binding
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    CompanyRequest,
    FinancialStatementsSource,
    IdScheme,
    IssuerIdentifierSource,
)
from factorlab.runtime.monitor import monitor_client

log = logging.getLogger("factorlab.fundamentals")
DATASET = "fundamentals.filings"
JOB_ERRORS = (ClickHouseError, OSError, RuntimeError, ValueError)
# Snapshot datasets collected for the whole coverage list every run (F-053).
EARNINGS_DATASETS = ("fundamentals.earnings_events", "fundamentals.estimates")
# Every per-company dataset the cycle collects after the statements (same CompanyRequest).
COMPANY_DATASETS = (*EARNINGS_DATASETS, "fundamentals.shareholding", "ref.corporate_actions")
# Links a filer's regulator id (padded) to an entity: (id, entity_id) -> None.
Linker = Callable[[str, UUID], None]
# One collection run per binding: CompanyRequest -> {pipeline: outcome}.
Collector = Callable[[CompanyRequest], dict[str, Any]]
# service name -> a monitor client with ``.error(code, message, **fields)``.
Monitor = Callable[[str], Any]


@dataclass(frozen=True, slots=True)
class FundamentalsMarket:
    """What makes a fundamentals cycle one market's.

    ``market`` is the bindings market (``USA``), ``country_code`` the coverage members'
    and alias scope country (``US``), ``alias_kind`` the regulator-id alias the
    statements sink attaches to issuers (``cik``), ``scheme`` the ``CompanyRef`` id
    scheme, ``service`` the daemon's monitor/log name and ``default_after`` its daily
    run time (UTC).
    """

    market: str
    country_code: str
    alias_kind: str
    scheme: IdScheme
    service: str
    default_after: time


class Store(Protocol):
    """What a cycle needs from ``FundamentalsStore`` (tests use an in-memory one)."""

    def entities_for(self, alias_kind: str, values: Sequence[str]) -> dict[str, UUID]: ...
    def latest_acceptance(self, entity_ids: Sequence[UUID]) -> dict[UUID, datetime]: ...
    def reported_facts(self, entity_id: UUID) -> list[ReportedFact]: ...
    def last_standardized(self, entity_id: UUID, *, mapping: str = ...) -> datetime | None: ...
    def write_standardized(
        self, entity_id: UUID, facts: Sequence[StandardizedFact], *, mapping: str = ...
    ) -> int: ...
    def start_computation(
        self, *, dataset: str, code_version: str, parameters: dict[str, Any]
    ) -> UUID: ...
    def finish_computation(
        self, *, input_rows: int, rows: int, status: str, error: str | None = None
    ) -> None: ...


def primary_binding(bindings: Sequence[Binding], profile: FundamentalsMarket) -> Binding:
    market = profile.market
    chosen = [
        b for b in bindings if b.dataset == DATASET and b.market == market and b.role == "primary"
    ]
    if len(chosen) != 1:
        raise ValueError(
            f"{profile.service} needs exactly one primary {DATASET} binding for {market}"
        )
    return chosen[0]


def identifier_source_for(provider: str) -> IssuerIdentifierSource:
    """The provider's issuer-id lookup (its package must already be imported)."""
    found = [
        cls
        for cls in _subclasses(IssuerIdentifierSource)
        if getattr(cls, "provider", None) == provider
    ]
    if len(found) != 1:
        raise ValueError(f"provider {provider!r} has {len(found)} IssuerIdentifierSource classes")
    return found[0]()


def _subclasses(cls: type) -> list[type]:
    out: list[type] = []
    for sub in cls.__subclasses__():
        out.append(sub)
        out.extend(_subclasses(sub))
    return out


def mapper_for_source(source: FinancialStatementsSource) -> ConceptMapper:
    for taxonomy in sorted(source.taxonomies):
        try:
            return mapper_for(taxonomy)
        except KeyError:
            continue
    raise ValueError(f"no ConceptMapper for taxonomies {sorted(source.taxonomies)}")


def plan_companies(
    coverage: CoverageReader,
    policy: CoveragePolicy,
    identifiers: IssuerIdentifierSource,
    profile: FundamentalsMarket,
) -> tuple[list[CompanyRef], list[str], dict[str, UUID]]:
    """Coverage members -> regulator refs (the profile's country only), the symbols left
    unmapped, and the entity each filer's covered listing belongs to (only where its
    listings agree)."""
    country = profile.country_code
    members = [m for m in coverage.members(policy) if m.country_code == country]
    symbols = sorted({m.symbol for m in members})
    found = identifiers.lookup(symbols, country_code=country)
    refs = {
        found[s].padded: CompanyRef(found[s].id, s, country_code=country, scheme=profile.scheme)
        for s in symbols
        if s in found
    }
    owners: dict[str, set[str]] = {}
    for m in members:
        if m.entity_id and m.symbol in found:
            owners.setdefault(found[m.symbol].padded, set()).add(m.entity_id)
    entities = {key: UUID(next(iter(ids))) for key, ids in owners.items() if len(ids) == 1}
    return (
        sorted(refs.values(), key=lambda r: r.padded),
        [s for s in symbols if s not in found],
        entities,
    )


def link_issuers(
    store: Store, entities: dict[str, UUID], link: Linker | None, profile: FundamentalsMarket
) -> list[str]:
    """Link each covered filer nothing links yet to its covered listing's entity.

    The statements sink otherwise resolves a new filer by ticker and parks it when the
    ticker is ambiguous (two listings of one name, e.g. a broker and a universe identity
    for the same issuer). The coverage list names the exact listing held or watched, so
    its entity is the better anchor.
    """
    if link is None or not entities:
        return []
    known = store.entities_for(profile.alias_kind, sorted(entities))
    new = [key for key in sorted(entities) if key not in known]
    for key in new:
        link(key, entities[key])
    return new


def due_companies(
    store: Store,
    source: FinancialStatementsSource,
    companies: Sequence[CompanyRef],
    profile: FundamentalsMarket,
) -> list[CompanyRef]:
    """Never-stored filers, and stored ones with a filing newer than what we hold."""
    entities = store.entities_for(profile.alias_kind, [c.padded for c in companies])
    latest = store.latest_acceptance(list(entities.values()))
    fresh = [c for c in companies if entities.get(c.padded) not in latest]
    known = [c for c in companies if entities.get(c.padded) in latest]
    if not known:
        return fresh
    # Each filer against its own newest stored filing: one shared (oldest) watermark
    # flagged nearly every filer every day.
    by_watermark: dict[datetime, list[CompanyRef]] = {}
    for c in known:
        by_watermark.setdefault(latest[entities[c.padded]], []).append(c)
    changed: set[str] = set()
    for since in sorted(by_watermark):
        changed |= source.changed_since(by_watermark[since], since)
    return fresh + [c for c in known if c.padded in changed]


def standardize(
    store: Store,
    mapper: ConceptMapper,
    entity_ids: Sequence[UUID],
    *,
    rebuild: bool = False,
    code_version: str = "dev",
) -> dict[str, int]:
    store.start_computation(
        dataset="fundamentals.standardized",
        code_version=code_version,
        parameters={
            "entities": sorted(str(e) for e in entity_ids),
            "mapping": mapper.version,
            "rebuild": rebuild,
        },
    )
    facts_read = written = 0
    try:
        for entity in entity_ids:
            facts = store.reported_facts(entity)
            facts_read += len(facts)
            after = None if rebuild else store.last_standardized(entity, mapping=mapper.version)
            history = standardize_history(facts, mapper, emit_after=after)
            written += store.write_standardized(entity, history, mapping=mapper.version)
    except JOB_ERRORS as exc:
        store.finish_computation(
            input_rows=facts_read, rows=written, status="failed", error=redact(str(exc))[:240]
        )
        raise
    store.finish_computation(input_rows=facts_read, rows=written, status="success")
    return {"entities": len(entity_ids), "facts_read": facts_read, "rows_written": written}


def run_once(
    *,
    profile: FundamentalsMarket,
    store: Store,
    coverage: CoverageReader,
    policy: CoveragePolicy,
    identifiers: IssuerIdentifierSource,
    source: FinancialStatementsSource,
    fetch: Any,  # (CompanyRequest) -> RunSummary-like with .status / .rows_written
    mapper: ConceptMapper,
    rebuild: bool = False,
    link: Linker | None = None,
    earnings: Collector | None = None,
) -> dict[str, Any]:
    companies, unmapped, owners = plan_companies(coverage, policy, identifiers, profile)
    linked = link_issuers(store, owners, link, profile)
    due = companies if rebuild else due_companies(store, source, companies, profile)
    # Always one run (zero units when nothing is due) so the pipeline card stays fresh.
    summary = fetch(CompanyRequest(profile.market, tuple(due)))
    fetched = {"status": summary.status, "rows_written": summary.rows_written}
    entities = store.entities_for(
        profile.alias_kind, [c.padded for c in (companies if rebuild else due)]
    )
    standardized = standardize(store, mapper, sorted(entities.values(), key=str), rebuild=rebuild)
    collected = earnings(CompanyRequest(profile.market, tuple(companies))) if earnings else {}
    return {
        "coverage": len(companies),
        "unmapped": unmapped,
        "linked": linked,
        "fetched": len(due),
        "statements": fetched,
        "standardized": standardized,
        "mapping": mapper.version,
        "earnings": collected,
    }


def earnings_bindings(
    bindings: Sequence[Binding], providers: Sequence[str], profile: FundamentalsMarket
) -> list[Binding]:
    """Writing ``COMPANY_DATASETS`` bindings for the market whose provider this image ships."""
    shipped = set(providers)
    return [
        b
        for b in bindings
        if b.dataset in COMPANY_DATASETS
        and b.market == profile.market
        and b.writes
        and b.provider in shipped
    ]


def collect(
    bindings: Sequence[Binding],
    run: Callable[[Binding, CompanyRequest], Any],
    profile: FundamentalsMarket,
    *,
    monitor: Monitor = monitor_client,
) -> Collector:
    """A collector running every binding in turn; a failure is recorded, never raised."""

    def collector(request: CompanyRequest) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for binding in bindings:
            try:
                summary = run(binding, request)
                out[binding.pipeline] = {
                    "status": summary.status,
                    "rows_written": summary.rows_written,
                }
            except JOB_ERRORS as exc:
                log.error("%s failed: %s", binding.pipeline, type(exc).__name__)
                monitor(profile.service).error(
                    "earnings_run_failed",
                    redact(str(exc))[:240],
                    exception_type=type(exc).__name__,
                )
                out[binding.pipeline] = {"status": "failed", "error": type(exc).__name__}
        return out

    return collector


def link_alias(
    sink: Any, source: str, profile: FundamentalsMarket, value: str, entity_id: UUID
) -> None:
    """Attach the profile's regulator-id alias (padded) to an issuer entity."""
    sink.references.attach_alias(
        target_kind="entity",
        target_id=entity_id,
        alias_kind=profile.alias_kind,
        alias_value=value,
        scope_country=profile.country_code,
        scope_exchange=None,
        source=source,
        confidence="medium",
    )


def next_run(now: datetime, after: time) -> datetime:
    candidate = datetime.combine(now.date(), after, tzinfo=UTC)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


__all__ = [
    "COMPANY_DATASETS",
    "DATASET",
    "EARNINGS_DATASETS",
    "JOB_ERRORS",
    "Collector",
    "FundamentalsMarket",
    "Linker",
    "Store",
    "collect",
    "due_companies",
    "earnings_bindings",
    "identifier_source_for",
    "link_alias",
    "link_issuers",
    "mapper_for_source",
    "next_run",
    "plan_companies",
    "primary_binding",
    "run_once",
    "standardize",
]
