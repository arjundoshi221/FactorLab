"""Fundamentals for the coverage list: statements in, standardized history out (F-052).

One cycle:

1. read the coverage list (``configs/research/coverage.yaml`` through ``CoverageReader``);
2. map its US symbols to regulator ids with the binding provider's
   ``IssuerIdentifierSource``;
3. fetch every filer never stored, plus stored filers whose ``changed_since`` reports a
   filing accepted after the newest one we hold, through the primary
   ``fundamentals.filings`` binding (any ``FinancialStatementsSource`` vendor);
4. standardize the fetched entities with the vendor taxonomy's ``ConceptMapper`` and write
   only knowledge newer than the last standardized version (``--rebuild``: all of it).

``--daemon`` runs once at start and then daily after ``--after`` (UTC; 03:30 UTC is after
the SEC's 22:00 ET last acceptance in both EST and EDT).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, time, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from clickhouse_connect.driver.exceptions import ClickHouseError

from factorlab.core.logging import configure_logging, redact
from factorlab.core.paths import config_dir
from factorlab.fundamentals import (
    MAPPING_VERSION,
    ConceptMapper,
    CoveragePolicy,
    CoverageReader,
    ReportedFact,
    StandardizedFact,
    mapper_for,
    standardize_history,
)
from factorlab.ingest.bindings import Binding, load_bindings
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    CompanyRequest,
    FinancialStatementsSource,
    IssuerIdentifierSource,
)
from factorlab.ingest.errors import AuthRequired
from factorlab.ingest.registry import load_providers, source_for
from factorlab.runtime.monitor import MonitoredEvent, monitor_client

log = logging.getLogger("factorlab.fundamentals-us")
stop = MonitoredEvent()
SERVICE = "fundamentals-us"
DATASET = "fundamentals.filings"
JOB_ERRORS = (ClickHouseError, OSError, RuntimeError, ValueError)
# The regulator-id alias the statements sink attaches to issuers (SEC CIK).
ALIAS_KIND = "cik"
# Links a filer's regulator id (padded CIK) to an entity: (cik, entity_id) -> None.
Linker = Callable[[str, UUID], None]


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


def primary_binding(bindings: Sequence[Binding], market: str = "USA") -> Binding:
    chosen = [
        b for b in bindings if b.dataset == DATASET and b.market == market and b.role == "primary"
    ]
    if len(chosen) != 1:
        raise ValueError(f"{SERVICE} needs exactly one primary {DATASET} binding for {market}")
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
    out = []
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
) -> tuple[list[CompanyRef], list[str], dict[str, UUID]]:
    """Coverage members -> regulator refs (US only), the symbols left unmapped, and the
    entity each filer's covered listing belongs to (only where its listings agree)."""
    members = [m for m in coverage.members(policy) if m.country_code == "US"]
    symbols = sorted({m.symbol for m in members})
    found = identifiers.lookup(symbols, country_code="US")
    refs = {found[s].padded: CompanyRef(found[s].cik, s) for s in symbols if s in found}
    owners: dict[str, set[str]] = {}
    for m in members:
        if m.entity_id and m.symbol in found:
            owners.setdefault(found[m.symbol].padded, set()).add(m.entity_id)
    entities = {cik: UUID(next(iter(ids))) for cik, ids in owners.items() if len(ids) == 1}
    return (
        sorted(refs.values(), key=lambda r: r.padded),
        [s for s in symbols if s not in found],
        entities,
    )


def link_issuers(store: Store, entities: dict[str, UUID], link: Linker | None) -> list[str]:
    """Link each covered filer nothing links yet to its covered listing's entity.

    The statements sink otherwise resolves a new filer by ticker and parks it when the
    ticker is ambiguous (two listings of one name, e.g. a broker and a universe identity
    for the same issuer). The coverage list names the exact listing held or watched, so
    its entity is the better anchor.
    """
    if link is None or not entities:
        return []
    known = store.entities_for(ALIAS_KIND, sorted(entities))
    new = [cik for cik in sorted(entities) if cik not in known]
    for cik in new:
        link(cik, entities[cik])
    return new


def due_companies(
    store: Store, source: FinancialStatementsSource, companies: Sequence[CompanyRef]
) -> list[CompanyRef]:
    """Never-stored filers, and stored ones with a filing newer than what we hold."""
    entities = store.entities_for(ALIAS_KIND, [c.padded for c in companies])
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
    store: Store,
    coverage: CoverageReader,
    policy: CoveragePolicy,
    identifiers: IssuerIdentifierSource,
    source: FinancialStatementsSource,
    fetch: Any,  # (CompanyRequest) -> RunSummary-like with .status / .rows_written
    mapper: ConceptMapper,
    rebuild: bool = False,
    link: Linker | None = None,
) -> dict[str, Any]:
    companies, unmapped, owners = plan_companies(coverage, policy, identifiers)
    linked = link_issuers(store, owners, link)
    due = companies if rebuild else due_companies(store, source, companies)
    # Always one run (zero units when nothing is due) so the pipeline card stays fresh.
    summary = fetch(CompanyRequest("USA", tuple(due)))
    fetched = {"status": summary.status, "rows_written": summary.rows_written}
    entities = store.entities_for(ALIAS_KIND, [c.padded for c in (companies if rebuild else due)])
    standardized = standardize(store, mapper, sorted(entities.values(), key=str), rebuild=rebuild)
    return {
        "coverage": len(companies),
        "unmapped": unmapped,
        "linked": linked,
        "fetched": len(due),
        "statements": fetched,
        "standardized": standardized,
        "mapping": MAPPING_VERSION,
    }


def link_cik(sink: Any, source: str, cik: str, entity_id: UUID) -> None:
    sink.references.attach_alias(
        target_kind="entity",
        target_id=entity_id,
        alias_kind=ALIAS_KIND,
        alias_value=cik,
        scope_country="US",
        scope_exchange=None,
        source=source,
        confidence="medium",
    )


def next_run(now: datetime, after: time) -> datetime:
    candidate = datetime.combine(now.date(), after, tzinfo=UTC)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factorlab-ingest-us fundamentals", description=__doc__)
    parser.add_argument(
        "--coverage",
        default=None,
        help="coverage policy YAML (default: <config>/research/coverage.yaml)",
    )
    parser.add_argument("--rebuild", action="store_true", help="refetch and restandardize all")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--after", default="03:30", help="daemon run time, HH:MM UTC")
    args = parser.parse_args(argv)
    configure_logging(component="ingest-us", service=SERVICE)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    from factorlab.ingest.engine import run_binding
    from factorlab.storage.fundamentals_store import ClickHouseCoverageReader, FundamentalsStore
    from factorlab.storage.sinks import ClickHouseSinks

    binding = primary_binding(load_bindings().bindings)
    load_providers([binding.provider])
    path = Path(args.coverage) if args.coverage else config_dir() / "research" / "coverage.yaml"
    policy = CoveragePolicy.from_yaml(path.read_text(encoding="utf-8"))
    after = time.fromisoformat(args.after)
    rebuild = args.rebuild
    while True:
        sink = ClickHouseSinks.from_environment("USA")
        try:
            source = source_for(binding)
            if not isinstance(source, FinancialStatementsSource):
                raise ValueError(f"{binding.provider} is not a FinancialStatementsSource")
            summary = run_once(
                store=FundamentalsStore(sink.client),
                coverage=ClickHouseCoverageReader(sink.client),
                policy=policy,
                identifiers=identifier_source_for(binding.provider),
                source=source,
                fetch=partial(run_binding, binding, source, sink),
                mapper=mapper_for_source(source),
                rebuild=rebuild,
                link=partial(link_cik, sink, binding.provider),
            )
            log.info("Fundamentals run complete", extra={"summary": summary})
            rebuild = False
        except AuthRequired as exc:
            log.error("Fundamentals run needs credentials: %s", redact(str(exc)))
            monitor_client(SERVICE).error("fundamentals_auth", redact(str(exc))[:240])
            if not args.daemon:
                return 1
        except JOB_ERRORS as exc:
            log.error("Fundamentals run failed: %s", type(exc).__name__)
            monitor_client(SERVICE).error(
                "fundamentals_run_failed", redact(str(exc))[:240], exception_type=type(exc).__name__
            )
            if not args.daemon:
                return 1
        finally:
            sink.close()
        if not args.daemon:
            return 0
        wake = next_run(datetime.now(UTC), after)
        while not stop.is_set() and datetime.now(UTC) < wake:
            stop.wait(30)
        if stop.is_set():
            return 0


if __name__ == "__main__":
    sys.exit(main())
