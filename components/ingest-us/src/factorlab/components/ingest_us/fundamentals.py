"""Fundamentals for the coverage list: statements in, standardized history out (F-052).

One cycle:

1. read the coverage list (``configs/research/coverage.yaml`` through ``CoverageReader``);
2. map its US symbols to regulator ids with the binding provider's
   ``IssuerIdentifierSource``;
3. fetch every filer never stored, plus stored filers whose ``changed_since`` reports a
   filing accepted after the newest one we hold, through the primary
   ``fundamentals.filings`` binding (any ``FinancialStatementsSource`` vendor);
4. standardize the fetched entities with the vendor taxonomy's ``ConceptMapper`` and write
   only knowledge newer than the last standardized version (``--rebuild``: all of it);
5. collect earnings events and estimates (F-053) for every mapped company through each
   writing ``fundamentals.earnings_events`` / ``fundamentals.estimates`` binding (Finnhub's
   calendar, surprises and recommendation trends; EDGAR's 8-K earnings releases). These
   are snapshots, so an unchanged day writes nothing; one binding failing (a missing
   ``FINNHUB_API_KEY``) never blocks the others or the statements.

The cycle itself is market-neutral and lives in ``factorlab.orchestration.fundamentals``;
this module is its US profile (``USA`` bindings, ``US`` coverage members, ``cik`` alias)
plus the process loop, and re-exports the cycle's functions bound to ``US_PROFILE``.

``--daemon`` runs once at start and then daily after ``--after`` (UTC; 03:30 UTC is after
the SEC's 22:00 ET last acceptance in both EST and EDT).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, time
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

from factorlab.core.logging import configure_logging, redact
from factorlab.core.paths import config_dir
from factorlab.fundamentals import ConceptMapper, CoveragePolicy, CoverageReader
from factorlab.ingest.bindings import Binding, load_bindings
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    CompanyRequest,
    FinancialStatementsSource,
    IssuerIdentifierSource,
)
from factorlab.ingest.errors import AuthRequired
from factorlab.ingest.registry import load_providers, source_for
from factorlab.orchestration import fundamentals as cycle
from factorlab.orchestration.fundamentals import (
    DATASET,
    EARNINGS_DATASETS,
    JOB_ERRORS,
    Collector,
    FundamentalsMarket,
    Linker,
    Store,
    identifier_source_for,
    mapper_for_source,
    next_run,
    standardize,
)
from factorlab.runtime.monitor import MonitoredEvent, monitor_client

log = logging.getLogger("factorlab.fundamentals-us")
stop = MonitoredEvent()
US_PROFILE = FundamentalsMarket(
    market="USA",
    country_code="US",
    alias_kind="cik",  # the regulator-id alias the statements sink attaches (SEC CIK)
    scheme="cik",
    service="fundamentals-us",
    # After the SEC's 22:00 ET last acceptance in both EST and EDT.
    default_after=time(3, 30),
)
SERVICE = US_PROFILE.service
ALIAS_KIND = US_PROFILE.alias_kind


def primary_binding(bindings: Sequence[Binding]) -> Binding:
    return cycle.primary_binding(bindings, US_PROFILE)


def plan_companies(
    coverage: CoverageReader, policy: CoveragePolicy, identifiers: IssuerIdentifierSource
) -> tuple[list[CompanyRef], list[str], dict[str, UUID]]:
    return cycle.plan_companies(coverage, policy, identifiers, US_PROFILE)


def link_issuers(store: Store, entities: dict[str, UUID], link: Linker | None) -> list[str]:
    return cycle.link_issuers(store, entities, link, US_PROFILE)


def due_companies(
    store: Store, source: FinancialStatementsSource, companies: Sequence[CompanyRef]
) -> list[CompanyRef]:
    return cycle.due_companies(store, source, companies, US_PROFILE)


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
    earnings: Collector | None = None,
) -> dict[str, Any]:
    return cycle.run_once(
        profile=US_PROFILE,
        store=store,
        coverage=coverage,
        policy=policy,
        identifiers=identifiers,
        source=source,
        fetch=fetch,
        mapper=mapper,
        rebuild=rebuild,
        link=link,
        earnings=earnings,
    )


def earnings_bindings(bindings: Sequence[Binding], providers: Sequence[str]) -> list[Binding]:
    return cycle.earnings_bindings(bindings, providers, US_PROFILE)


def collect(
    bindings: Sequence[Binding], run: Callable[[Binding, CompanyRequest], Any]
) -> Collector:
    # Read monitor_client at call time so tests can replace it on this module.
    return cycle.collect(bindings, run, US_PROFILE, monitor=monitor_client)


def link_cik(sink: Any, source: str, cik: str, entity_id: UUID) -> None:
    cycle.link_alias(sink, source, US_PROFILE, cik, entity_id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factorlab-ingest-us fundamentals", description=__doc__)
    parser.add_argument(
        "--coverage",
        default=None,
        help="coverage policy YAML (default: <config>/research/coverage.yaml)",
    )
    parser.add_argument("--rebuild", action="store_true", help="refetch and restandardize all")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument(
        "--after",
        default=US_PROFILE.default_after.strftime("%H:%M"),
        help="daemon run time, HH:MM UTC",
    )
    args = parser.parse_args(argv)
    configure_logging(component="ingest-us", service=SERVICE)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    from factorlab.components.ingest_us.providers import PROVIDERS
    from factorlab.ingest.engine import run_binding
    from factorlab.storage.fundamentals_store import ClickHouseCoverageReader, FundamentalsStore
    from factorlab.storage.sinks import ClickHouseSinks

    bindings = load_bindings().bindings
    binding = primary_binding(bindings)
    extras = earnings_bindings(bindings, PROVIDERS)
    load_providers(sorted({binding.provider, *(b.provider for b in extras)}))
    path = Path(args.coverage) if args.coverage else config_dir() / "research" / "coverage.yaml"
    policy = CoveragePolicy.from_yaml(path.read_text(encoding="utf-8"))
    after = time.fromisoformat(args.after)
    rebuild = args.rebuild
    while True:
        sink = ClickHouseSinks.from_environment(US_PROFILE.market)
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
                earnings=collect(
                    extras,
                    lambda b, request, sink=sink: run_binding(b, source_for(b), sink, request),
                ),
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


__all__ = [
    "ALIAS_KIND",
    "DATASET",
    "EARNINGS_DATASETS",
    "JOB_ERRORS",
    "SERVICE",
    "US_PROFILE",
    "CompanyRequest",
    "collect",
    "due_companies",
    "earnings_bindings",
    "identifier_source_for",
    "link_cik",
    "link_issuers",
    "main",
    "mapper_for_source",
    "next_run",
    "plan_companies",
    "primary_binding",
    "run_once",
    "standardize",
]


if __name__ == "__main__":
    sys.exit(main())
