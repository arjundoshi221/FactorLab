"""NSE provider: XBRL parsing, relay files, relayed sources and the PC relay (ADR-0021)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from factorlab.ingest.datasets import FetchUnit
from factorlab.ingest.datasets.fundamentals import (
    CompanyRef,
    CompanyRequest,
    FundamentalFilingRecord,
    LineItemRecord,
)
from factorlab.ingest.errors import PartialNormalizationError, PermanentError
from factorlab.ingest.provider import RawCapture
from factorlab.sources.nse import xbrl
from factorlab.sources.nse.common import nse_date, nse_datetime
from factorlab.sources.nse.relay import NseClient, RelayError, run
from factorlab.sources.nse.relay_files import (
    Bundle,
    Wanted,
    WantedSymbol,
    document_key,
    latest_bundle,
    safe_symbol,
    write_atomic,
)
from factorlab.sources.nse.settings import NseSettings
from factorlab.sources.nse.statements_source import NseFinancialResults
from factorlab.sources.nse.symbol_map import NseSymbolMap, read_master

RELIANCE = "INE002A01018"
T0 = datetime(2026, 12, 11, 13, 0, tzinfo=UTC)

INSTANCE = """<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
  xmlns:cap="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
 <xbrli:context id="OneD"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:context id="FourD"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:context id="OneI"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
  <xbrli:period><xbrli:instant>2026-09-30</xbrli:instant></xbrli:period></xbrli:context>
 <xbrli:context id="Seg"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
  <xbrli:segment><xbrldi:explicitMember dimension="cap:D">cap:OilMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
  <xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
 <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
 <xbrli:unit id="INRPerShare"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unitNumerator>
  <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
 <cap:ISIN contextRef="OneD">{isin}</cap:ISIN>
 <cap:NatureOfReportStandaloneConsolidated contextRef="OneD">{nature}</cap:NatureOfReportStandaloneConsolidated>
 <cap:DateOfEndOfReportingPeriod contextRef="OneD">2026-09-30</cap:DateOfEndOfReportingPeriod>
 <cap:DateOfEndOfFinancialYear contextRef="OneD">2027-03-31</cap:DateOfEndOfFinancialYear>
 <cap:ReportingQuarter contextRef="OneD">Second quarter</cap:ReportingQuarter>
 <cap:RevenueFromOperations contextRef="OneD" unitRef="INR" decimals="-7">3328610000000</cap:RevenueFromOperations>
 <cap:RevenueFromOperations contextRef="FourD" unitRef="INR" decimals="-7">6447110000000</cap:RevenueFromOperations>
 <cap:RevenueFromOperations contextRef="Seg" unitRef="INR" decimals="-7">1</cap:RevenueFromOperations>
 <cap:Assets contextRef="OneI" unitRef="INR" decimals="-7">22750330000000</cap:Assets>
 <cap:DilutedEarningsPerShare contextRef="OneD" unitRef="INRPerShare" decimals="2">21.84</cap:DilutedEarningsPerShare>
 <cap:Nothing contextRef="OneD" unitRef="INR" xsi:nil="true"/>
</xbrli:xbrl>"""

URL = "https://nsearchives.nseindia.in/corporate/xbrl/INTEGRATED_FILING_INDAS_1_30102026093254_WEB.xml"
LISTING = {
    "data": [
        {
            "type": "Integrated Filing- Financials",
            "consolidated": "Consolidated",
            "broadcast_Date": "30-Oct-2026 21:32:55",
            "qe_Date": "30-SEP-2026",
            "type_Sub": "Original",
            "xbrl": URL,
        },
        {"type": "Integrated Filing- Governance", "xbrl": URL.replace("_1_", "_2_")},
    ],
    "totalCount": 2,
}


def instance(isin: str = RELIANCE, nature: str = "Consolidated") -> str:
    return INSTANCE.format(isin=isin, nature=nature)


# -- xbrl ---------------------------------------------------------------------------


def test_parse_keeps_plain_numeric_facts_and_metadata() -> None:
    parsed = xbrl.parse(instance())
    assert parsed.meta("ISIN") == RELIANCE and parsed.consolidated is True
    assert parsed.meta_date("DateOfEndOfFinancialYear") == date(2027, 3, 31)
    facts = {(f.tag, f.period_start): f for f in parsed.facts}
    assert set(facts) == {
        ("Assets", None),
        ("DilutedEarningsPerShare", date(2026, 7, 1)),
        ("RevenueFromOperations", date(2026, 4, 1)),
        ("RevenueFromOperations", date(2026, 7, 1)),
    }  # the segment fact and the nil fact are gone
    assert facts[("RevenueFromOperations", date(2026, 7, 1))].value == Decimal(3328610000000)
    assert facts[("DilutedEarningsPerShare", date(2026, 7, 1))].unit == "INR/shares"
    assert facts[("Assets", None)].period_end == date(2026, 9, 30)


def test_parse_refuses_non_instances_and_entities() -> None:
    with pytest.raises(xbrl.XbrlError):
        xbrl.parse("<html/>")
    with pytest.raises(xbrl.XbrlError):
        xbrl.parse('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x/>')
    assert xbrl.parse(instance(nature="Standalone")).consolidated is False


# -- dates and files ----------------------------------------------------------------


def test_nse_dates_are_ist_and_case_insensitive() -> None:
    assert nse_datetime("16-Jan-2025 20:20:54") == datetime(2025, 1, 16, 14, 50, 54, tzinfo=UTC)
    assert nse_datetime("21-OCT-2026 16:25:15") == datetime(2026, 10, 21, 10, 55, 15, tzinfo=UTC)
    assert nse_datetime("-") is None and nse_datetime(None) is None
    assert nse_date("30-SEP-2026") == date(2026, 9, 30)
    assert nse_date("05/06/2026") == date(2026, 6, 5)


def test_symbols_are_safe_path_segments() -> None:
    assert safe_symbol(" m&m ") == "M&M" and safe_symbol("BAJAJ-AUTO") == "BAJAJ-AUTO"
    for bad in ("../x", "A/B", "", ".."):
        with pytest.raises(ValueError):
            safe_symbol(bad)
    assert document_key(URL) == "INTEGRATED_FILING_INDAS_1_30102026093254_WEB"


def test_wanted_and_bundle_round_trip(tmp_path: Path) -> None:
    wanted = Wanted(T0, (WantedSymbol("RELIANCE", RELIANCE, frozenset({"A"})),))
    assert Wanted.from_json(wanted.to_json()) == wanted
    bundle = Bundle("RELIANCE", "results", T0, {"integrated": LISTING}, {URL: "x"}, RELIANCE)
    assert Bundle.from_json(bundle.to_json()) == bundle
    folder = tmp_path / "inbox" / "RELIANCE" / "results"
    write_atomic(folder / "20261210T000000Z.json", b"{}")
    write_atomic(folder / bundle.file_name(), bundle.to_json())
    (folder / ".20261212T000000Z.json.part").write_bytes(b"partial")
    assert latest_bundle(tmp_path, "RELIANCE", "results") == folder / "20261211T130000Z.json"


# -- the statements source ----------------------------------------------------------


def _source(relay: Path) -> NseFinancialResults:
    return NseFinancialResults(NseSettings(relay_dir=relay), clock=lambda: T0)


def _drop(relay: Path, when: datetime, documents: dict[str, str]) -> None:
    bundle = Bundle("RELIANCE", "results", when, {"integrated": LISTING}, documents, RELIANCE)
    write_atomic(relay / "inbox" / "RELIANCE" / "results" / bundle.file_name(), bundle.to_json())


def test_plan_needs_isin_refs_with_symbols() -> None:
    source = _source(Path("."))
    ref = CompanyRef(RELIANCE, "RELIANCE", country_code="IN", scheme="isin")
    units = source.plan(CompanyRequest("IND", (ref, ref)))
    assert [(u.name, u.source_channel, dict(u.params)) for u in units] == [
        (f"results:{RELIANCE}", "nse:results", {"isin": RELIANCE, "symbol": "RELIANCE"})
    ]
    with pytest.raises(ValueError):
        source.plan(CompanyRequest("IND", (CompanyRef("320193"),)))


def test_fetch_reads_the_newest_bundle_and_normalizes_it(tmp_path: Path) -> None:
    source = _source(tmp_path)
    unit = FetchUnit(
        f"results:{RELIANCE}", "nse:results", params={"isin": RELIANCE, "symbol": "RELIANCE"}
    )
    with pytest.raises(PermanentError):
        source.fetch(unit)
    _drop(tmp_path, T0, {URL: instance()})
    capture = source.fetch(unit)
    assert capture.transport == "file" and capture.metadata["isin"] == RELIANCE
    records = list(source.normalize(capture))
    header = records[0]
    assert isinstance(header, FundamentalFilingRecord)
    assert header.accession_number == "NSE:INTEGRATED_FILING_INDAS_1_30102026093254_WEB"
    assert header.accepted_at == datetime(2026, 10, 30, 16, 2, 55, tzinfo=UTC)
    assert (header.filing_date, header.period_end) == (date(2026, 10, 30), date(2026, 9, 30))
    assert (header.fiscal_year, header.fiscal_period, header.period_type) == (
        2027,
        "Q2",
        "quarterly",
    )
    items = [r for r in records if isinstance(r, LineItemRecord)]
    assert len(items) == 4 and {i.taxonomy for i in items} == {"ind-as"}
    assert all(i.issuer.alias_kind == "isin" and i.issuer.alias_value == RELIANCE for i in items)


def test_standalone_filings_use_their_own_taxonomy(tmp_path: Path) -> None:
    _drop(tmp_path, T0, {URL: instance(nature="Standalone")})
    source = _source(tmp_path)
    capture = source.fetch(
        FetchUnit("results:x", "nse:results", params={"isin": RELIANCE, "symbol": "RELIANCE"})
    )
    taxonomies = {r.taxonomy for r in source.normalize(capture) if isinstance(r, LineItemRecord)}
    assert taxonomies == {"ind-as-sa"}


def test_a_document_for_another_isin_is_refused(tmp_path: Path) -> None:
    _drop(tmp_path, T0, {URL: instance(isin="INE040A01034")})
    source = _source(tmp_path)
    capture = source.fetch(
        FetchUnit("results:x", "nse:results", params={"isin": RELIANCE, "symbol": "RELIANCE"})
    )
    with pytest.raises(PartialNormalizationError) as caught:
        source.normalize(capture)
    assert caught.value.rows == ()


def test_changed_since_needs_a_newer_bundle_with_documents(tmp_path: Path) -> None:
    source = _source(tmp_path)
    ref = CompanyRef(RELIANCE, "RELIANCE", country_code="IN", scheme="isin")
    assert source.changed_since([ref], T0) == frozenset()
    _drop(tmp_path, T0.replace(hour=14), {})
    assert source.changed_since([ref], T0) == frozenset()  # nothing new in it
    _drop(tmp_path, T0.replace(hour=15), {URL: instance()})
    assert source.changed_since([ref], T0) == frozenset({RELIANCE})
    assert source.changed_since([ref], T0.replace(hour=16)) == frozenset()


def test_symbol_map_reads_the_relayed_master(tmp_path: Path) -> None:
    master = "SYMBOL,NAME OF COMPANY, SERIES, ISIN NUMBER\nRELIANCE,Reliance,EQ,INE002A01018\nBAD,x,EQ,INE000000000\n"
    assert read_master(master) == {"RELIANCE": RELIANCE, "BAD": "INE000000000"}
    (tmp_path / "equity_master.csv").write_text(master, encoding="utf-8")
    found = NseSymbolMap(NseSettings(relay_dir=tmp_path)).lookup(["reliance", "BAD", "TCS"])
    assert list(found) == ["RELIANCE"]  # BAD's ISIN fails its check digit; TCS is unknown
    assert found["RELIANCE"].scheme == "isin" and found["RELIANCE"].padded == RELIANCE
    assert (
        NseSymbolMap(NseSettings(relay_dir=tmp_path)).lookup(["RELIANCE"], country_code="US") == {}
    )


# -- the relay ------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self) -> Any:
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class FakeSession:
    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes, self.calls = routes, []

    def get(self, url: str, **_: Any) -> FakeResponse:
        self.calls.append(url)
        for key, body in self.routes.items():
            if key in url:
                return body if isinstance(body, FakeResponse) else FakeResponse(200, body)
        return FakeResponse(404, "missing")


def _client(routes: dict[str, Any]) -> tuple[NseClient, FakeSession]:
    session = FakeSession(routes)
    return NseClient(NseSettings(), session=session, sleep=lambda _: None), session  # type: ignore[arg-type]


ROUTES: dict[str, Any] = {
    "EQUITY_L.csv": "SYMBOL,ISIN NUMBER\nRELIANCE,INE002A01018\n",
    "integrated-filing-results": LISTING,
    "corporates-financial-results": [],
    "corporate-share-holdings-master": [],
    "corporates-corporateActions": [],
    "corporate-board-meetings": [],
    "INTEGRATED_FILING_INDAS_1_": instance(),
}


def test_relay_ships_new_documents_only(tmp_path: Path) -> None:
    client, session = _client(ROUTES)
    wanted = Wanted(T0, (WantedSymbol("RELIANCE", RELIANCE),))
    summary = run(wanted, tmp_path, client, clock=lambda: T0)
    assert summary == {"symbols": 1, "documents": {"RELIANCE": 1}, "failed": {}}
    assert (tmp_path / "equity_master.csv").exists()
    bundle = Bundle.from_json(
        (tmp_path / "inbox/RELIANCE/results/20261211T130000Z.json").read_bytes()
    )
    assert list(bundle.documents) == [URL]  # the Governance row's document is never fetched
    for kind in ("shareholding", "corporate_actions", "board_meetings"):
        assert latest_bundle(tmp_path, "RELIANCE", kind) is not None  # type: ignore[arg-type]

    client, session = _client(ROUTES)
    known = WantedSymbol("RELIANCE", RELIANCE, frozenset({document_key(URL)}))
    run(Wanted(T0, (known,)), tmp_path / "again", client, clock=lambda: T0)
    assert not any("INTEGRATED_FILING_INDAS_1_" in call for call in session.calls)


def test_relay_isolates_a_failing_symbol(tmp_path: Path) -> None:
    routes = {"symbol=BROKEN": FakeResponse(403, "denied"), **ROUTES}  # first match wins
    client, _ = _client(routes)
    wanted = Wanted(T0, (WantedSymbol("BROKEN"), WantedSymbol("RELIANCE", RELIANCE)))
    summary = run(wanted, tmp_path, client, clock=lambda: T0)
    assert list(summary["failed"]) == ["BROKEN"] and summary["documents"] == {"RELIANCE": 1}


def test_relay_refuses_documents_off_the_archive() -> None:
    client, _ = _client(ROUTES)
    with pytest.raises(RelayError):
        client.document("https://evil.example/x.xml")
    with pytest.raises(RelayError):
        client.document(URL.replace("https", "http"))


def test_results_quarter_follows_the_april_fiscal_year() -> None:
    from factorlab.sources.nse.board_meetings_source import results_quarter

    assert results_quarter(date(2026, 10, 30)) == (2027, 2, date(2026, 9, 30))
    assert results_quarter(date(2026, 4, 24)) == (2026, 4, date(2026, 3, 31))
    assert results_quarter(date(2026, 1, 16)) == (2026, 3, date(2025, 12, 31))
    assert results_quarter(date(2026, 7, 17)) == (2027, 1, date(2026, 6, 30))
    assert results_quarter(date(2026, 6, 30)) == (
        2026,
        4,
        date(2026, 3, 31),
    )  # meeting on the end day


def test_board_meetings_keep_results_only_and_a_moved_date_is_known_when_announced() -> None:
    from factorlab.sources.nse.board_meetings_source import NseBoardMeetings

    meetings = [
        {
            "bm_date": "30-Oct-2026",
            "bm_purpose": "Financial Results",
            "bm_desc": "",
            "bm_timestamp": "20-Oct-2026 10:00:00",
        },
        {
            "bm_date": "28-Oct-2026",
            "bm_purpose": "Board Meeting Intimation",
            "bm_desc": "to approve the financial results",
            "bm_timestamp": "10-Oct-2026 10:00:00",
        },
        {
            "bm_date": "30-Oct-2026",
            "bm_purpose": "Financial Results",
            "bm_desc": "",
            "bm_timestamp": "25-Oct-2026 10:00:00",
        },
        {
            "bm_date": "05-Nov-2026",
            "bm_purpose": "Fund Raising",
            "bm_desc": "debentures",
            "bm_timestamp": "01-Nov-2026 10:00:00",
        },
    ]
    bundle = Bundle("RELIANCE", "board_meetings", T0, {"meetings": meetings}, {}, RELIANCE)
    capture = RawCapture(
        body=bundle.to_json(),
        request_key=f"board_meetings:{RELIANCE}",
        transport="file",
        fetched_at=T0,
        metadata={"isin": RELIANCE, "symbol": "RELIANCE"},
    )
    (event,) = NseBoardMeetings(NseSettings()).normalize(capture)
    assert (event.event_key, event.status, event.report_date) == (
        "FY2027Q2",
        "scheduled",
        date(2026, 10, 30),
    )
    # The 30th was first announced on 20 October (04:30 UTC), not with the earlier notice.
    assert event.observed_at == datetime(2026, 10, 20, 4, 30, tzinfo=UTC)
    assert event.issuer.alias_kind == "isin" and event.issuer.alias_value == RELIANCE


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("Dividend - Rs 6 Per Share", [("dividend", {"cash_amount": Decimal(6)})]),
        (
            "Annual General Meeting / Final Dividend Rs.5.50/- Per Equity Share",
            [("dividend", {"cash_amount": Decimal("5.50")})],
        ),
        ("Bonus 1:1", [("split", {"split_from": 2, "split_to": 1, "kind": "bonus"})]),
        ("Bonus 3:2", [("split", {"split_from": 5, "split_to": 2, "kind": "bonus"})]),
        (
            "Face Value Split From Rs.10/- To Rs.2/-",
            [("split", {"split_from": 5, "split_to": 1, "kind": "face_value"})],
        ),
        (
            "Face Value Consolidation From Rs 1 Per Share To Rs 10 Per Share",
            [("split", {"split_from": 1, "split_to": 10, "kind": "face_value"})],
        ),
        ("Rights 1:15 @ Premium Rs 1247", [("rights", {"kind": "rights"})]),
        ("Demerger", [("spinoff", {"kind": "spinoff"})]),
        ("Annual General Meeting", []),
    ],
)
def test_corporate_action_subjects(subject: str, expected: list[Any]) -> None:
    from factorlab.sources.nse.holdings_source import actions_in

    assert actions_in(subject) == expected


def test_shareholding_keeps_each_dissemination_and_skips_bad_percentages() -> None:
    from factorlab.sources.nse.holdings_source import NseShareholding

    master = [
        {
            "date": "30-SEP-2026",
            "broadcastDate": "21-OCT-2026 16:25:15",
            "pr_and_prgrp": "50.44",
            "public_val": "49.56",
            "employeeTrusts": "0",
            "recordId": "1",
            "revisedData": "N",
        },
        {
            "date": "30-SEP-2026",
            "broadcastDate": "25-OCT-2026 10:00:00",
            "pr_and_prgrp": "50.40",
            "public_val": "49.60",
            "employeeTrusts": "-",
            "recordId": "2",
            "revisedData": "Y",
        },
        {
            "date": "30-JUN-2026",
            "broadcastDate": "16-JUL-2026 19:24:44",
            "pr_and_prgrp": "150",
            "public_val": "x",
            "employeeTrusts": None,
            "recordId": "3",
        },
    ]
    bundle = Bundle("RELIANCE", "shareholding", T0, {"master": master}, {}, RELIANCE)
    capture = RawCapture(
        body=bundle.to_json(),
        request_key=f"shareholding:{RELIANCE}",
        transport="file",
        fetched_at=T0,
        metadata={"isin": RELIANCE, "symbol": "RELIANCE"},
    )
    records = NseShareholding(NseSettings()).normalize(capture)
    assert [(r.category, r.percent, r.revised) for r in records] == [
        ("employee_trusts", Decimal(0), False),
        ("promoter", Decimal("50.44"), False),
        ("public", Decimal("49.56"), False),
        ("promoter", Decimal("50.40"), True),
        ("public", Decimal("49.60"), True),
    ]
    assert records[0].observed_at == datetime(2026, 10, 21, 10, 55, 15, tzinfo=UTC)
    assert records[0].issuer_hint is not None and records[0].issuer_hint.exchange_code == "NSE"
