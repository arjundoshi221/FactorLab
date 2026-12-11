"""``fundamentals-in``: Indian fundamentals for the coverage list (F-056, ADR-0021).

The market-neutral cycle (``factorlab.orchestration.fundamentals``) under the India profile:
``IND`` bindings, ``IN`` coverage members, ISIN as the issuer alias. NSE refuses the VPS,
so this daemon never calls it; the PC relay (``deploy/nse-relay.ps1``) does, and the two
meet in the relay directory (``NseSettings.relay_dir``):

1. write ``wanted.json``: every India coverage symbol, and for the ones already mapped to
   an ISIN the XBRL documents already stored, so the relay downloads only new ones;
2. run the cycle: map symbols to ISINs from the relayed equity master, fetch the filers
   never stored or with a newer relayed bundle (the NSE sources read bundles from disk),
   standardize them with the Ind-AS mapper, and collect the other India datasets.

``--daemon`` runs once at start and then daily after ``--after`` (UTC; 20:30 UTC is 02:00
IST, after the evening results rush and the relay's 22:30 IST run).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, time
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from factorlab.core.logging import configure_logging, redact
from factorlab.core.paths import config_dir
from factorlab.fundamentals import CoveragePolicy, CoverageReader
from factorlab.ingest.bindings import load_bindings, provider_settings_data
from factorlab.ingest.datasets.fundamentals import FinancialStatementsSource
from factorlab.ingest.errors import AuthRequired
from factorlab.ingest.registry import load_providers, source_for
from factorlab.orchestration import fundamentals as cycle
from factorlab.orchestration.fundamentals import (
    JOB_ERRORS,
    FundamentalsMarket,
    identifier_source_for,
    mapper_for_source,
    next_run,
)
from factorlab.runtime.monitor import MonitoredEvent, monitor_client
from factorlab.sources.nse.relay_files import (
    WANTED_FILE,
    Wanted,
    WantedSymbol,
    safe_symbol,
    write_atomic,
)
from factorlab.sources.nse.settings import NseSettings

log = logging.getLogger("factorlab.fundamentals-in")
stop = MonitoredEvent()
IN_PROFILE = FundamentalsMarket(
    market="IND",
    country_code="IN",
    alias_kind="isin",
    scheme="isin",
    service="fundamentals-in",
    default_after=time(20, 30),
)
SERVICE = IN_PROFILE.service
ACCESSION_PREFIX = "NSE:"


class WantedStore(Protocol):
    def entities_for(self, alias_kind: str, values: Sequence[str]) -> dict[str, UUID]: ...
    def accessions_for(self, entity_ids: Sequence[UUID]) -> dict[UUID, set[str]]: ...


def wanted(
    coverage: CoverageReader,
    policy: CoveragePolicy,
    identifiers: Any,
    store: WantedStore,
    *,
    now: datetime,
) -> Wanted:
    """The relay's work list: every India coverage symbol and what is already stored."""
    symbols = sorted(
        {m.symbol.strip().upper() for m in coverage.members(policy) if m.country_code == "IN"}
    )
    refs = identifiers.lookup(symbols, country_code="IN")
    isins = {s: refs[s].padded for s in symbols if s in refs}
    entities = store.entities_for(IN_PROFILE.alias_kind, sorted(set(isins.values())))
    stored = store.accessions_for(sorted(set(entities.values()), key=str))
    items: list[WantedSymbol] = []
    for symbol in symbols:
        isin = isins.get(symbol)
        entity = entities.get(isin) if isin else None
        accessions = stored.get(entity, set()) if entity is not None else set()
        known = {
            a.removeprefix(ACCESSION_PREFIX) for a in accessions if a.startswith(ACCESSION_PREFIX)
        }
        try:
            items.append(WantedSymbol(safe_symbol(symbol), isin, frozenset(known)))
        except ValueError:
            log.warning("skipping coverage symbol %r: not an NSE symbol", symbol)
    return Wanted(now, tuple(items))


def write_wanted(relay_dir: Path, work: Wanted) -> Path:
    path = relay_dir / WANTED_FILE
    write_atomic(path, work.to_json())
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="factorlab-ingest-india fundamentals", description=__doc__
    )
    parser.add_argument(
        "--coverage",
        default=None,
        help="coverage policy YAML (default: <config>/research/coverage.yaml)",
    )
    parser.add_argument("--rebuild", action="store_true", help="restandardize everything relayed")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument(
        "--after",
        default=IN_PROFILE.default_after.strftime("%H:%M"),
        help="daemon run time, HH:MM UTC",
    )
    args = parser.parse_args(argv)
    configure_logging(component="ingest-india", service=SERVICE)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    from factorlab.components.ingest_india.providers import PROVIDERS
    from factorlab.ingest.engine import run_binding
    from factorlab.storage.fundamentals_store import ClickHouseCoverageReader, FundamentalsStore
    from factorlab.storage.sinks import ClickHouseSinks

    bindings = load_bindings().bindings
    binding = cycle.primary_binding(bindings, IN_PROFILE)
    extras = cycle.earnings_bindings(bindings, PROVIDERS, IN_PROFILE)
    load_providers(sorted({binding.provider, *(b.provider for b in extras)}))
    path = Path(args.coverage) if args.coverage else config_dir() / "research" / "coverage.yaml"
    policy = CoveragePolicy.from_yaml(path.read_text(encoding="utf-8"))
    after = time.fromisoformat(args.after)
    relay_dir = NseSettings.model_validate(provider_settings_data("nse")).relay_dir
    rebuild = args.rebuild
    while True:
        sink = ClickHouseSinks.from_environment(IN_PROFILE.market)
        try:
            source = source_for(binding)
            if not isinstance(source, FinancialStatementsSource):
                raise ValueError(f"{binding.provider} is not a FinancialStatementsSource")
            store = FundamentalsStore(sink.client)
            coverage = ClickHouseCoverageReader(sink.client)
            identifiers = identifier_source_for(binding.provider)
            work = wanted(coverage, policy, identifiers, store, now=datetime.now(UTC))
            write_wanted(relay_dir, work)
            summary = cycle.run_once(
                profile=IN_PROFILE,
                store=store,
                coverage=coverage,
                policy=policy,
                identifiers=identifiers,
                source=source,
                fetch=partial(run_binding, binding, source, sink),
                mapper=mapper_for_source(source),
                rebuild=rebuild,
                link=partial(cycle.link_alias, sink, binding.provider, IN_PROFILE),
                earnings=cycle.collect(
                    extras,
                    lambda b, request, sink=sink: run_binding(b, source_for(b), sink, request),
                    IN_PROFILE,
                    monitor=monitor_client,
                ),
            )
            summary["wanted"] = len(work.symbols)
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


__all__ = ["IN_PROFILE", "SERVICE", "main", "wanted", "write_wanted"]


if __name__ == "__main__":
    sys.exit(main())
