"""GET .../instruments/{kind}/{id}/ownership (F-056): shareholding and corporate actions."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi.testclient import TestClient

from factorlab.components.api.app import app
from factorlab.components.api.instruments import Instrument
from factorlab.components.api.ownership import Service, service
from factorlab.storage.company_events_store import CorporateActionRow, ShareholdingRow

LISTING, SECURITY, ENTITY = UUID(int=1), UUID(int=2), UUID(int=3)
SEP, JUN = date(2026, 9, 30), date(2026, 6, 30)
SEEN = datetime(2026, 10, 21, 10, 55, tzinfo=UTC)


class Instruments:
    def instrument(self, kind, id):
        return Instrument(
            kind=kind,
            id=id,
            listing_id=LISTING,
            security_id=SECURITY,
            entity_id=ENTITY,
            symbol="RELIANCE",
            name="Reliance Industries",
            country="IN",
            exchange="NSE",
            instrument_type="common",
            active=True,
            configured=True,
        )


class Reader:
    def __init__(self):
        self.calls = []

    def shareholding(self, entity_id, *, as_of):
        self.calls.append(("shareholding", entity_id, as_of))
        return [
            ShareholdingRow(SEP, "public", Decimal("49.56"), False, SEEN, "nse"),
            ShareholdingRow(SEP, "promoter", Decimal("50.40"), True, SEEN.replace(day=25), "nse"),
            ShareholdingRow(JUN, "promoter", Decimal("50.48"), False, SEEN.replace(month=7), "nse"),
        ]

    def corporate_actions(self, security_id, *, as_of):
        self.calls.append(("actions", security_id, as_of))
        return [
            CorporateActionRow(
                date(2026, 6, 5),
                "dividend",
                None,
                None,
                None,
                Decimal(6),
                "INR",
                "Dividend - Rs 6 Per Share",
                "nse",
            ),
            CorporateActionRow(
                date(2024, 10, 28), "split", None, 2, 1, None, None, "Bonus 1:1", "nse"
            ),
        ]


def test_ownership_groups_quarters_and_lists_actions():
    reader = Reader()
    app.dependency_overrides[service] = lambda: Service(Instruments(), reader)
    try:
        response = TestClient(app).get(
            f"/hub/api/v1/market-data/instruments/listing/{LISTING}/ownership",
            params={"as_of": "2026-11-01T00:00:00Z", "quarters": 1},
        )
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    body = response.json()
    assert body["categories"] == ["promoter", "public"]
    (period,) = body["shareholding"]
    assert period["period_end"] == "2026-09-30" and period["revised"] is True
    assert period["percent"] == {"public": 49.56, "promoter": 50.4}
    assert period["observed_at"].startswith("2026-10-25")
    assert [a["action_type"] for a in body["corporate_actions"]] == ["dividend", "split"]
    assert body["corporate_actions"][1]["split_from"] == 2
    moment = datetime(2026, 11, 1, tzinfo=UTC)
    assert reader.calls == [("shareholding", ENTITY, moment), ("actions", SECURITY, moment)]
