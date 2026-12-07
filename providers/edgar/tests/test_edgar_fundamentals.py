"""P8 proof: EDGAR fundamentals as a new provider + dataset through the engine."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from factorlab.ingest.bindings import Binding
from factorlab.ingest.datasets import InstrumentRecord, InstrumentRef
from factorlab.ingest.datasets.fundamentals import CompanyRef, CompanyRequest
from factorlab.ingest.engine import run_binding
from factorlab.ingest.errors import AuthRequired
from factorlab.ingest.provider import ingestion_run
from factorlab.sources.edgar.fundamentals_source import EdgarCompanyFacts, EdgarSettings
from factorlab.storage.canonical_ids import filing_id
from factorlab.storage.sinks import ClickHouseSinks
from factorlab.storage.sinks.fundamentals import unit_class
from factorlab.storage.v2_us import V2USStorage
from factorlab.testkit import conformance as kit
from factorlab.testkit.fake_clickhouse import FakeClickHouse

NOW = datetime(2026, 9, 24, 3, 0, tzinfo=UTC)
BINDING = Binding(dataset="fundamentals.filings", market="USA", provider="edgar")


class Response:
    def __init__(self, body, status=200):
        self.content, self.status_code = body, status
        self.headers = {"Content-Type": "application/json", "Set-Cookie": "x"}


class Session:
    def __init__(self, body, submissions=None):
        self.body = body
        self.submissions = submissions if submissions is not None else _case("aapl_submissions")
        self.agents = []

    def get(self, url, headers=None, timeout=None):
        self.agents.append((headers or {}).get("User-Agent"))
        if "CIK0000320193" not in url:
            return Response(b"{}", 200)
        return Response(self.submissions if "/submissions/" in url else self.body, 200)


def _source(session, agent="FactorLab research@example.com"):
    return EdgarCompanyFacts(
        EdgarSettings(), session=session, clock=lambda: NOW, secret=lambda name, default="": agent
    )


def _case(name):
    return {n: c for n, c, _ in kit.cases("edgar", "fundamentals.filings")}[name].body


def _facts():
    return _case("aapl_companyfacts")


def test_unit_mapping():
    assert unit_class("USD") == ("currency", "USD")
    assert unit_class("USD/shares") == ("usd_per_share", "USD")
    assert unit_class("shares") == ("shares", None)
    assert unit_class("pure") == ("ratio", None)


def test_missing_user_agent_is_auth_required():
    with pytest.raises(AuthRequired):
        _source(Session(b"{}"), agent="").fetch(
            _source(Session(b"{}")).plan(CompanyRequest("USA", (CompanyRef("320193"),)))[0]
        )


def test_fundamentals_learn_the_cik_alias_then_resolve_by_it():
    db = FakeClickHouse(exchanges={"XNAS": ("XNAS", "US", "USD")})
    sinks = ClickHouseSinks(V2USStorage(db))
    with ingestion_run(sinks, pipeline="seed", source="eodhd", market_code="USA") as ctx:
        sinks.upsert_instruments(
            [
                InstrumentRecord(
                    ref=InstrumentRef(
                        "eodhd_symbol", "AAPL.US", "XNAS", "AAPL", "US", isin="US0378331005"
                    ),
                    name="Apple Inc.",
                    product_type="common",
                    currency="USD",
                )
            ],
            provenance=ctx.provenance(source_channel="eodhd:seed", raw_id=None, as_of_time=NOW),
        )
        ctx.succeed_unit("seed", 1)
    session = Session(_facts())
    request = CompanyRequest("USA", (CompanyRef("320193", "AAPL"),))
    summary = run_binding(BINDING, _source(session), sinks, request)
    # companyfacts: 3 filings + 5 line items; submissions: 4 financial filings (the Form 4
    # is skipped), one of them (the 8-K) not seen in company facts.
    assert (summary.status, summary.rows_written) == ("success", 12)
    assert session.agents == ["FactorLab research@example.com"] * 2

    [entity] = [e["entity_id"] for e in db.rows("ref.entities")]
    cik_alias = [a for a in db.rows("ref.identifier_aliases") if a["alias_kind"] == "cik"]
    assert [(a["alias_value"], a["target_id"], a["confidence"]) for a in cik_alias] == [
        ("0000320193", entity, "medium")
    ]

    filings = {f["accession_number"]: f for f in db.rows("fundamentals.filings")}
    ten_q = filings["0000320193-26-000071"]
    assert ten_q["filing_id"] == filing_id("sec", "0000320193-26-000071")
    assert (ten_q["period_type"], ten_q["fiscal_period"], ten_q["period_end"]) == (
        "quarterly",
        "Q3",
        date(2026, 6, 27),
    )
    # Submissions add the exact acceptance time; company facts' fiscal period survives.
    accepted = datetime(2026, 8, 1, 10, 1, 36, tzinfo=UTC)
    assert (ten_q["accepted_at"], ten_q["filed_at"]) == (accepted, accepted)
    assert filings["0000320193-26-000080"]["is_amendment"] is True
    eight_k = filings["0000320193-26-000085"]
    assert (eight_k["form_type"], eight_k["fiscal_period"]) == ("8-K", None)
    assert "0000320193-26-000090" not in filings  # Form 4 is out of scope
    eps = next(
        i
        for i in db.rows("fundamentals.line_items")
        if i["tag"] == "us-gaap:EarningsPerShareDiluted"
    )
    assert (eps["unit"], eps["currency_code"], eps["period_type"]) == (
        "usd_per_share",
        "USD",
        "duration",
    )
    assets = next(i for i in db.rows("fundamentals.line_items") if i["tag"] == "us-gaap:Assets")
    assert (assets["period_type"], assets["context_ref"]) == ("point", "CY2026Q2I")
    assert all(i["entity_id"] == entity for i in db.rows("fundamentals.line_items"))

    # Second run without a ticker hint resolves through the learned alias.
    again = run_binding(
        BINDING, _source(Session(_facts())), sinks, CompanyRequest("USA", (CompanyRef("320193"),))
    )
    assert (again.status, again.rows_written) == ("success", 12)
    # Re-reading company facts (no acceptance time) keeps the stored one.
    assert {f["accession_number"]: f for f in db.rows("fundamentals.filings")}[
        "0000320193-26-000071"
    ]["accepted_at"] == accepted


def test_unknown_issuer_is_parked():
    db = FakeClickHouse()
    sinks = ClickHouseSinks(V2USStorage(db))
    summary = run_binding(
        BINDING, _source(Session(_facts())), sinks, CompanyRequest("USA", (CompanyRef("320193"),))
    )
    assert summary.rows_written == 0
    assert db.rows("fundamentals.filings") == []
    assert any(r["alias_value"] == "0000320193" for r in db.log["meta.unresolved_entities"])


def _recent(*filings):
    forms, accepted = zip(*filings, strict=True) if filings else ((), ())
    return json.dumps(
        {"filings": {"recent": {"form": list(forms), "acceptanceDateTime": list(accepted)}}}
    ).encode()


class Submissions:
    def __init__(self, by_cik):
        self.by_cik = by_cik

    def get(self, url, headers=None, timeout=None):
        for cik, body in self.by_cik.items():
            if f"CIK{cik}" in url:
                return Response(body, 200)
        return Response(b"not json", 200)


def test_changed_since_counts_only_statement_filings():
    since = datetime(2026, 9, 1, tzinfo=UTC)
    source = _source(
        Submissions(
            {
                # Only an 8-K and a Form 4 since the watermark: nothing to refetch.
                "0000000001": _recent(
                    ("8-K", "2026-09-10T16:05:00.000Z"),
                    ("4", "2026-09-12T20:00:00.000Z"),
                    ("10-Q", "2026-08-01T16:00:00.000Z"),
                ),
                # A 10-Q since the watermark: refetch.
                "0000000002": _recent(("10-Q", "2026-09-05T16:00:00.000Z")),
            }
        )
    )
    companies = [CompanyRef("1"), CompanyRef("2"), CompanyRef("3")]
    # CIK 3 is unreadable: reported as changed rather than risk a missed filing.
    assert source.changed_since(companies, since) == {"0000000002", "0000000003"}
