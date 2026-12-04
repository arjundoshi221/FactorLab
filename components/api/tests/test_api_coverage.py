"""Watchlist and coverage status routes (F-052)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient

from factorlab.components.api.app import app
from factorlab.components.api.coverage import Service, load_policy, service
from factorlab.components.api.instruments import Instrument
from factorlab.fundamentals import CoverageMember, CoveragePolicy

LISTING = UUID(int=1)
INDIA = UUID(int=3)
ENTITY = UUID(int=9)
URL = "/hub/api/v1/market-data"


class Instruments:
    def instrument(self, kind, id):
        if id not in (LISTING, INDIA):
            raise HTTPException(404, "Instrument not found")
        return Instrument(
            kind="listing",
            id=id,
            listing_id=id,
            security_id=UUID(int=2),
            entity_id=ENTITY,
            symbol="ACME" if id == LISTING else "TCS",
            name="Acme",
            country="US" if id == LISTING else "IN",
            exchange="NYSE",
            instrument_type="common",
            active=True,
            configured=True,
        )


class Store:
    def __init__(self, held=False):
        self.entries: dict[UUID, dict] = {}
        self.held = held
        self.writes: list[tuple] = []

    def watchlist_entry(self, listing_id):
        return self.entries.get(listing_id)

    def is_held(self, listing_id):
        return self.held

    def set_watchlist(self, listing_id, *, entity_id, active, note="", added_by="hub"):
        self.writes.append((listing_id, entity_id, active, note))
        now = datetime(2026, 12, 4, tzinfo=UTC)
        old = self.entries.get(listing_id, {})
        self.entries[listing_id] = {
            "active": active,
            "note": note if active else old.get("note", ""),
            "added_by": added_by,
            "added_at": old.get("added_at", now),
            "updated_at": now,
        }
        return self.entries[listing_id]


class Members:
    def members(self, policy):
        return [CoverageMember(str(LISTING), str(ENTITY), "ACME", "US", ("holding", "watchlist"))]


def api(store, policy=("holding", "watchlist")):
    app.dependency_overrides[service] = lambda: Service(
        Instruments(), store, Members(), CoveragePolicy(policy)
    )
    return TestClient(app)


def teardown_function():
    app.dependency_overrides.clear()


def test_add_and_remove_from_the_watchlist():
    store = Store()
    client = api(store)
    status = client.get(f"{URL}/coverage/listing/{LISTING}").json()
    assert (status["covered"], status["reasons"], status["watchlist"]) == (False, [], False)
    added = client.put(f"{URL}/watchlist/{LISTING}", json={"note": "AI capex"}).json()
    assert added["covered"] and added["reasons"] == ["watchlist"] and added["note"] == "AI capex"
    assert store.writes[-1] == (LISTING, ENTITY, True, "AI capex")
    removed = client.delete(f"{URL}/watchlist/{LISTING}").json()
    assert removed["watchlist"] is False and removed["covered"] is False
    assert removed["added_at"] == added["added_at"]


def test_a_holding_is_covered_without_the_watchlist():
    status = api(Store(held=True)).get(f"{URL}/coverage/listing/{LISTING}").json()
    assert status["covered"] and status["reasons"] == ["holding"]
    assert status["fundamentals_supported"] is True


def test_a_reason_outside_the_policy_does_not_cover():
    status = (
        api(Store(held=True), policy=("watchlist",)).get(f"{URL}/coverage/listing/{LISTING}").json()
    )
    assert status["reasons"] == ["holding"] and status["covered"] is False


def test_non_us_listings_say_fundamentals_are_not_supported_yet():
    body = api(Store()).put(f"{URL}/watchlist/{INDIA}").json()
    assert body["watchlist"] and body["fundamentals_supported"] is False


def test_cross_site_writes_and_unknown_listings_are_refused():
    store = Store()
    client = api(store)
    assert (
        client.put(
            f"{URL}/watchlist/{LISTING}", headers={"sec-fetch-site": "cross-site"}
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"{URL}/watchlist/{LISTING}", headers={"origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert store.writes == []
    assert client.put(f"{URL}/watchlist/{UUID(int=77)}").status_code == 404


def test_coverage_list_and_shipped_policy():
    body = api(Store()).get(f"{URL}/coverage").json()
    assert body["items"][0]["symbol"] == "ACME"
    assert body["items"][0]["reasons"] == ["holding", "watchlist"]
    assert load_policy().reasons == ("holding", "watchlist")
