"""Source conformance for one provider (docs/architecture/07 §13.1).

A provider cannot ship a source without recorded fixtures that prove:
``normalize`` is deterministic and offline, its records are valid for the
dataset, and ``plan`` honours the declared capabilities.

Each provider's ``tests/test_conformance.py`` pulls the suite in with::

    from factorlab.testkit.source_conformance import conformance_tests

    globals().update(conformance_tests("upstox"))
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import requests as http

from factorlab.ingest.datasets import DATASETS
from factorlab.ingest.datasets.earnings import (
    EarningsEventRecord,
    EarningsEventsSource,
    EstimateRecord,
    EstimatesSource,
)
from factorlab.ingest.datasets.fundamentals import (
    FinancialStatementsSource,
    FundamentalFilingRecord,
    LineItemRecord,
)
from factorlab.ingest.registry import load_providers, registered, source_for
from factorlab.testkit import conformance as kit


def _check_statements(cls: Any, name: str, records: list[Any]) -> None:
    """FinancialStatementsSource contract (ADR-0019): what downstream mappers rely on."""
    accessions = {r.accession_number for r in records if isinstance(r, FundamentalFilingRecord)}
    for record in records:
        if isinstance(record, LineItemRecord):
            assert record.taxonomy in cls.taxonomies, f"{name}: undeclared {record.taxonomy}"
            assert record.unit, f"{name}: {record.tag} has no unit"
            if accessions:  # a capture that carries headers carries every item's header
                assert record.accession_number in accessions, f"{name}: orphan line item"
        elif isinstance(record, FundamentalFilingRecord):
            assert record.form_type, f"{name}: {record.accession_number} has no form"


def _check_events(cls: Any, name: str, records: list[Any]) -> None:
    """EarningsEventsSource contract (F-053): one record per event, reported means known."""
    keys = [r.event_key for r in records]
    assert len(keys) == len(set(keys)), f"{name}: an event appears twice in one capture"
    for record in records:
        assert isinstance(record, EarningsEventRecord), name
        if record.status == "reported":
            known = (record.eps_actual, record.revenue_actual, record.accession_number)
            assert any(v is not None for v in known), f"{name}: {record.event_key} has no result"
        else:
            assert record.report_date is not None, f"{name}: a scheduled event needs a date"


def _check_estimates(cls: Any, name: str, records: list[Any]) -> None:
    """EstimatesSource contract (F-053): one value per key, analyst rows name their author."""
    from factorlab.ingest.datasets.earnings import snapshot_key

    keys = [(r.issuer, snapshot_key(r)) for r in records]
    assert len(keys) == len(set(keys)), f"{name}: an estimate appears twice in one capture"
    for record in records:
        assert isinstance(record, EstimateRecord), name
        if record.kind == "analyst":
            assert record.broker or record.analyst, f"{name}: an analyst row names no author"


# Capability class -> record checks every implementation must pass on its fixtures.
CAPABILITY_CHECKS: dict[type, Callable[[Any, str, list[Any]], None]] = {
    FinancialStatementsSource: _check_statements,
    EarningsEventsSource: _check_events,
    EstimatesSource: _check_estimates,
}


def _source(provider: str, dataset_id: str, cls: type) -> Any:
    return source_for(kit.binding_for(provider, dataset_id, cls))


def _primary_refs(record: Any) -> Iterator[Any]:
    for name in ("ref", "instrument", "contract"):
        if hasattr(record, name):
            yield getattr(record, name)


def conformance_tests(provider: str) -> dict[str, Callable[..., Any]]:
    """The conformance tests (and their ``offline`` fixture) for *provider*'s sources."""
    load_providers([provider])
    sources = sorted((key, cls) for key, cls in registered().items() if key[0] == provider)
    assert sources, f"{provider} registers no dataset sources"
    ids = [dataset for (_, dataset), _ in sources]

    @pytest.fixture
    def offline(monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("normalize() must not touch the network")

        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket, "create_connection", refuse)
        monkeypatch.setattr(http.Session, "request", refuse)

    @pytest.mark.parametrize(("key", "cls"), sources, ids=ids)
    def test_every_source_has_fixtures(key: tuple[str, str], cls: type) -> None:
        _, dataset_id = key
        assert kit.cases(provider, dataset_id), (
            f"add captures under {kit.fixtures_dir(provider) / dataset_id}"
        )
        if DATASETS[dataset_id].request_type is not None:
            assert kit.requests(provider, dataset_id), f"add {dataset_id}/requests.json"

    @pytest.mark.parametrize(("key", "cls"), sources, ids=ids)
    def test_normalize_matches_fixtures_offline_and_deterministically(
        key: tuple[str, str], cls: type, offline: None
    ) -> None:
        _, dataset_id = key
        source = _source(provider, dataset_id, cls)
        spec = DATASETS[dataset_id]
        for name, capture, expected in kit.cases(provider, dataset_id):
            first = list(source.normalize(capture))
            assert kit.jsonable(first) == kit.jsonable(list(source.normalize(capture))), name
            assert expected is not None, (
                f"{name}: run `python -m factorlab.testkit.conformance regen {provider}`"
            )
            assert kit.jsonable(first) == expected, f"{name}: normalize output changed"
            for record in first:
                assert isinstance(record, spec.record_types), name
                for ref in _primary_refs(record):
                    if spec.requires_alias:
                        assert ref.has_alias, f"{name}: records must carry the provider alias"
                    if ref.has_alias and cls.capabilities.alias_kind:
                        assert ref.alias_kind == cls.capabilities.alias_kind, name
                if spec.has_resolution:
                    assert record.resolution in cls.capabilities.resolutions, name

    @pytest.mark.parametrize(("key", "cls"), sources, ids=ids)
    def test_capability_contract(key: tuple[str, str], cls: type, offline: None) -> None:
        _, dataset_id = key
        capability = DATASETS[dataset_id].capability
        if capability is None:
            pytest.skip(f"{dataset_id} predates the capability layer")
        assert issubclass(cls, capability), f"{cls.__name__} must subclass {capability.__name__}"
        check = CAPABILITY_CHECKS.get(capability)
        source = _source(provider, dataset_id, cls)
        for name, capture, _ in kit.cases(provider, dataset_id):
            if check is not None:
                check(cls, name, list(source.normalize(capture)))

    @pytest.mark.parametrize(("key", "cls"), sources, ids=ids)
    def test_plan_honours_capabilities(key: tuple[str, str], cls: type) -> None:
        _, dataset_id = key
        source = _source(provider, dataset_id, cls)
        caps = cls.capabilities
        for request in kit.requests(provider, dataset_id):
            units = list(source.plan(request))
            assert units, f"{dataset_id}: a non-empty request planned no units"
            assert len({unit.name for unit in units}) == len(units), "unit names must be unique"
            for unit in units:
                assert unit.source_channel.startswith(f"{source.instance}:"), unit
                assert len(unit.instruments) <= caps.max_batch, unit.name
                if caps.max_lookback and unit.start and unit.end:
                    assert unit.end - unit.start <= caps.max_lookback, unit.name

    return {
        "offline": offline,
        "test_every_source_has_fixtures": test_every_source_has_fixtures,
        "test_normalize_matches_fixtures_offline_and_deterministically": test_normalize_matches_fixtures_offline_and_deterministically,
        "test_plan_honours_capabilities": test_plan_honours_capabilities,
        "test_capability_contract": test_capability_contract,
    }
