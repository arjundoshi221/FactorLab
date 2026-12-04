"""ADR-0019: every source of a capability dataset subclasses its abstract class.

A vendor swap is a new subclass: these tests prove a fake second statements vendor
registers and runs through the same contract, and that classes which skip the
abstract layer are refused.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import ClassVar

import pytest

from factorlab.ingest.datasets import DATASETS, Capabilities, EntityRef, FetchUnit
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    CompanyRequest,
    FinancialStatementsSource,
    FundamentalFilingRecord,
    FundamentalsRow,
    IssuerIdentifierSource,
    LineItemRecord,
)
from factorlab.ingest.provider import RawCapture
from factorlab.ingest.registry import Registry, RegistryError

NOW = datetime(2026, 12, 4, tzinfo=UTC)
ISSUER = EntityRef("cik", "0000000001", "issuer")


class OtherVendorStatements(FinancialStatementsSource):
    """A stand-in second vendor: nothing outside this class changes to adopt it."""

    provider: ClassVar[str] = "othervendor"
    capabilities: ClassVar[Capabilities] = Capabilities(markets=frozenset({"USA"}))
    taxonomies: ClassVar[frozenset[str]] = frozenset({"othervendor"})

    def __init__(self, settings=None, *, instance: str = "othervendor") -> None:
        self.instance = instance

    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        return [
            FetchUnit(f"statements:{c.padded}", f"{self.instance}:statements")
            for c in request.companies
        ]

    def fetch(self, unit: FetchUnit) -> RawCapture:
        return RawCapture(body=b"{}", request_key=unit.name, transport="http", fetched_at=NOW)

    def normalize(self, capture: RawCapture) -> Sequence[FundamentalsRow]:
        return [
            FundamentalFilingRecord(ISSUER, "A-1", "10-Q", date(2026, 11, 1), "", accepted_at=NOW),
            LineItemRecord(
                ISSUER, "A-1", "othervendor", "revenue", date(2026, 9, 30), Decimal(1), "USD"
            ),
        ]

    def changed_since(self, companies: Sequence[CompanyRef], since: datetime) -> frozenset[str]:
        return frozenset(c.padded for c in companies)


def test_fundamentals_dataset_requires_the_statements_capability():
    assert DATASETS["fundamentals.filings"].capability is FinancialStatementsSource


def test_a_new_vendor_subclass_registers_and_satisfies_the_contract():
    registry = Registry()
    registry.register(OtherVendorStatements)
    source = OtherVendorStatements()
    units = source.plan(CompanyRequest("USA", (CompanyRef("1"),)))
    records = source.normalize(source.fetch(units[0]))
    assert {type(r) for r in records} == {FundamentalFilingRecord, LineItemRecord}
    assert source.changed_since([CompanyRef("1")], NOW) == {"0000000001"}


def test_a_source_outside_the_abstract_layer_is_refused():
    class Duck:  # right shape, wrong lineage
        provider: ClassVar[str] = "duck"
        dataset: ClassVar[str] = "fundamentals.filings"
        capabilities: ClassVar[Capabilities] = Capabilities(markets=frozenset({"USA"}))

        def plan(self, request): ...
        def fetch(self, unit): ...
        def normalize(self, capture): ...

    with pytest.raises(RegistryError, match="FinancialStatementsSource"):
        Registry().register(Duck)


def test_an_incomplete_subclass_is_refused():
    class Half(FinancialStatementsSource):
        provider: ClassVar[str] = "half"
        capabilities: ClassVar[Capabilities] = Capabilities(markets=frozenset({"USA"}))
        taxonomies: ClassVar[frozenset[str]] = frozenset()

        def plan(self, request):
            return []

        def fetch(self, unit):
            raise NotImplementedError

        def normalize(self, capture):
            return []

        # changed_since missing

    with pytest.raises(RegistryError, match="abstract"):
        Registry().register(Half)


def test_identifier_source_is_abstract():
    with pytest.raises(TypeError):
        IssuerIdentifierSource()  # type: ignore[abstract]

    class Fixed(IssuerIdentifierSource):
        provider: ClassVar[str] = "fixed"

        def lookup(self, symbols, *, country_code="US") -> Mapping[str, CompanyRef]:
            return {s: CompanyRef("1", s) for s in symbols}

    assert Fixed().lookup(["AAPL"])["AAPL"].padded == "0000000001"


def test_filing_record_requires_aware_acceptance_time():
    with pytest.raises(ValueError):
        FundamentalFilingRecord(
            ISSUER, "A-1", "10-Q", date(2026, 11, 1), "", accepted_at=datetime(2026, 11, 1)
        )
