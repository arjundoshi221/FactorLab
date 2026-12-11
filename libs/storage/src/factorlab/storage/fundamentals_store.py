"""ClickHouse glue for standardized fundamentals (F-052, ADR-0019).

- :class:`FundamentalsStore` reads an entity's as-reported facts (line items joined to
  their filing's acceptance time) and writes the standardizer's point-in-time history
  back to ``fundamentals.line_items`` as ``tag_standard='factorlab_standardized'`` rows,
  with ``derived.computations`` lineage.
- :class:`ClickHouseFundamentalsReader` is the :class:`FundamentalsReader` models and the
  API use.
- :class:`ClickHouseCoverageReader` is the :class:`CoverageReader` every planner uses.

Standardized row layout (one row per value per moment it became known):

- ``tag`` = canonical metric, ``filing_id`` = the input filing accepted last,
  ``as_of_time`` = the moment the value became known (that filing's acceptance).
- ``dimensions`` = ``{"as_of", "basis", "mapping"}``. It is part of the table key, so the
  annual and TTM values of one period, and successive versions of one value, never
  collapse into each other; a rerun with the same mapping rewrites identical keys.
- ``context_ref`` = ``{"fq", "fy", "method", "tags", "unit"}`` (the canonical unit).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from factorlab.fundamentals import (
    MAPPING_VERSION,
    Basis,
    CoverageMember,
    CoveragePolicy,
    CoverageReader,
    FundamentalsFrame,
    FundamentalsReader,
    ReportedFact,
    StandardizedFact,
    merge_members,
)
from factorlab.fundamentals import as_of as known_at
from factorlab.storage.clickhouse import _version
from factorlab.storage.computations import ComputationLog

STANDARD = "factorlab_standardized"
SOURCE = "factorlab"
DATASET = "fundamentals.standardized"

REPORTED_SQL = (
    "SELECT li.filing_id, f.accepted_at, li.tag, li.period_start, li.period_end, li.value, "
    "JSONExtractString(li.dimensions, 'xbrl_unit') AS xbrl_unit "
    "FROM (SELECT filing_id, tag, period_start, period_end, value, dimensions "
    "FROM fundamentals.line_items FINAL "
    "WHERE entity_id = {entity:UUID} AND tag_standard != 'factorlab_standardized' "
    "AND value IS NOT NULL) AS li "
    "INNER JOIN (SELECT filing_id, coalesce(accepted_at, filed_at) AS accepted_at "
    "FROM fundamentals.filings FINAL WHERE entity_id = {entity:UUID}) AS f "
    "ON li.filing_id = f.filing_id"
)
LAST_STANDARDIZED_SQL = (
    "SELECT max(as_of_time) FROM fundamentals.line_items FINAL "
    "WHERE entity_id = {entity:UUID} AND tag_standard = 'factorlab_standardized' "
    "AND JSONExtractString(dimensions, 'mapping') = {mapping:String}"
)
STANDARDIZED_SQL = (
    "SELECT filing_id, tag, statement, period_start, period_end, value, currency_code, "
    "context_ref, dimensions, as_of_time FROM fundamentals.line_items FINAL "
    "WHERE entity_id = {entity:UUID} AND tag_standard = 'factorlab_standardized' "
    "AND JSONExtractString(dimensions, 'mapping') = {mapping:String} "
    "AND JSONExtractString(dimensions, 'basis') = {basis:String} "
    "AND as_of_time <= {as_of:DateTime64(3, 'UTC')}"
)
ENTITIES_SQL = (
    "SELECT alias_value, target_id FROM ref.identifier_aliases FINAL "
    "WHERE alias_kind = {kind:String} AND target_kind = 'entity' AND valid_to IS NULL "
    "AND alias_value IN {values:Array(String)}"
)
LATEST_ACCEPTANCE_SQL = (
    "SELECT entity_id, max(coalesce(accepted_at, filed_at)) FROM fundamentals.filings FINAL "
    "WHERE entity_id IN {entities:Array(UUID)} GROUP BY entity_id"
)
ACCESSIONS_SQL = (
    "SELECT entity_id, accession_number FROM fundamentals.filings FINAL "
    "WHERE entity_id IN {entities:Array(UUID)}"
)
ISINS_SQL = (
    "SELECT l.listing_id, s.isin "
    "FROM (SELECT listing_id, security_id FROM ref.listings FINAL "
    "WHERE listing_id IN {ids:Array(UUID)}) AS l "
    "INNER JOIN (SELECT security_id, isin FROM ref.securities FINAL "
    "WHERE isin IS NOT NULL) AS s ON l.security_id = s.security_id"
)
HOLDINGS_SQL = (
    "SELECT o.listing_id, o.entity_id, l.trading_symbol, l.country_code "
    "FROM research.owned_listings AS o "
    "INNER JOIN (SELECT listing_id, trading_symbol, country_code FROM ref.listings FINAL) AS l "
    "ON o.listing_id = l.listing_id"
)
WATCHLIST_SQL = (
    "SELECT c.listing_id, c.entity_id, l.trading_symbol, l.country_code "
    "FROM (SELECT listing_id, entity_id FROM research.coverage FINAL "
    "WHERE reason = 'watchlist' AND active) AS c "
    "INNER JOIN (SELECT listing_id, trading_symbol, country_code FROM ref.listings FINAL) AS l "
    "ON c.listing_id = l.listing_id"
)
UNIVERSE_SQL = (
    "SELECT m.listing_id, NULL, l.trading_symbol, l.country_code "
    "FROM (SELECT listing_id FROM ref.universe_membership FINAL "
    "WHERE universe_id = {universe:String} AND effective_to IS NULL) AS m "
    "INNER JOIN (SELECT listing_id, trading_symbol, country_code FROM ref.listings FINAL) AS l "
    "ON m.listing_id = l.listing_id"
)

_STORED_UNIT = {"currency": "currency", "shares": "shares", "ratio": "ratio"}


def stored_unit(unit: str, currency: str | None) -> str:
    """Canonical unit -> the ``line_items.unit`` vocabulary the sink uses."""
    if unit == "per_share":
        return "usd_per_share" if currency == "USD" else "currency_per_share"
    return _STORED_UNIT.get(unit, "count")


def standardized_row(
    entity_id: UUID, fact: StandardizedFact, *, mapping: str, now: datetime
) -> dict[str, Any]:
    return {
        "filing_id": UUID(fact.filing),
        "entity_id": entity_id,
        "tag": fact.metric,
        "tag_standard": STANDARD,
        "statement": fact.statement,
        "period_end": fact.period_end,
        "period_start": fact.period_start,
        "period_type": "point" if fact.basis == "instant" else "duration",
        "value": fact.value.quantize(Decimal("0.0001")),
        "currency_code": fact.currency,
        "unit": stored_unit(fact.unit, fact.currency),
        "context_ref": json.dumps(
            {
                "fq": fact.fiscal_quarter,
                "fy": fact.fiscal_year,
                "method": fact.method,
                "tags": list(fact.source_tags),
                "unit": fact.unit,
            },
            sort_keys=True,
        ),
        "dimensions": json.dumps(
            {"as_of": fact.as_of.isoformat(), "basis": fact.basis, "mapping": mapping},
            sort_keys=True,
        ),
        "source": SOURCE,
        "raw_id": None,
        "as_of_time": fact.as_of,
        "ingested_at": now,
        "version": _version(now),
    }


def _text(value: object) -> str:
    """A FixedString column as text: clickhouse-connect returns bytes, NUL-padded."""
    raw = value.decode("utf-8") if isinstance(value, bytes) else str(value)
    return raw.strip(chr(0))


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class FundamentalsStore(ComputationLog):
    input_query = "fundamentals.line_items (as reported) joined to fundamentals.filings"

    def __init__(self, client: Any) -> None:
        self.client = client

    def entities_for(self, alias_kind: str, values: Sequence[str]) -> dict[str, UUID]:
        """Issuer entity per regulator id (``cik``) already attached by the sink."""
        if not values:
            return {}
        rows = self.client.query(
            ENTITIES_SQL, parameters={"kind": alias_kind, "values": sorted(set(values))}
        ).result_rows
        return {str(value): UUID(str(target)) for value, target in rows}

    def isins_for(self, listing_ids: Sequence[UUID]) -> dict[UUID, str]:
        """The ISIN of each listing's security (listings without one are absent).

        India fundamentals key filers by ISIN, which lives on ``ref.securities`` and is
        the same for a company's BSE and NSE listings.
        """
        if not listing_ids:
            return {}
        rows = self.client.query(
            ISINS_SQL, parameters={"ids": sorted(set(listing_ids), key=str)}
        ).result_rows
        out: dict[UUID, str] = {}
        for listing, isin in rows:
            text = _text(isin).strip().upper()
            if text:
                out[UUID(str(listing))] = text
        return out

    def accessions_for(self, entity_ids: Sequence[UUID]) -> dict[UUID, set[str]]:
        """Every stored filing's accession number per entity (entities with none are absent).

        The NSE relay (ADR-0021) is told these, so it downloads only documents not stored.
        """
        if not entity_ids:
            return {}
        rows = self.client.query(
            ACCESSIONS_SQL, parameters={"entities": sorted(set(entity_ids), key=str)}
        ).result_rows
        out: dict[UUID, set[str]] = {}
        for entity, accession in rows:
            out.setdefault(UUID(str(entity)), set()).add(_text(accession))
        return out

    def latest_acceptance(self, entity_ids: Sequence[UUID]) -> dict[UUID, datetime]:
        """The newest stored filing acceptance per entity (entities with none are absent)."""
        if not entity_ids:
            return {}
        rows = self.client.query(
            LATEST_ACCEPTANCE_SQL, parameters={"entities": sorted(set(entity_ids), key=str)}
        ).result_rows
        return {UUID(str(entity)): _utc(when) for entity, when in rows if when is not None}

    def reported_facts(self, entity_id: UUID) -> list[ReportedFact]:
        rows = self.client.query(REPORTED_SQL, parameters={"entity": entity_id}).result_rows
        return [
            ReportedFact(
                entity=str(entity_id),
                filing=str(filing),
                accepted_at=_utc(accepted),
                tag=tag,
                period_start=start,
                period_end=end,
                value=Decimal(value),
                unit=unit,
            )
            for filing, accepted, tag, start, end, value, unit in rows
            if unit
        ]

    def last_standardized(
        self, entity_id: UUID, *, mapping: str = MAPPING_VERSION
    ) -> datetime | None:
        rows = self.client.query(
            LAST_STANDARDIZED_SQL, parameters={"entity": entity_id, "mapping": mapping}
        ).result_rows
        value = rows[0][0] if rows else None
        # max() over no rows is the epoch, not NULL.
        if value is None or _utc(value).year <= 1970:
            return None
        return _utc(value)

    def write_standardized(
        self,
        entity_id: UUID,
        facts: Iterable[StandardizedFact],
        *,
        mapping: str = MAPPING_VERSION,
    ) -> int:
        now = datetime.now(UTC)
        rows = [standardized_row(entity_id, f, mapping=mapping, now=now) for f in facts]
        for start in range(0, len(rows), 50_000):
            self._insert("fundamentals.line_items", rows[start : start + 50_000])
        return len(rows)


class ClickHouseFundamentalsReader(FundamentalsReader):
    def __init__(self, client: Any, *, mapping: str = MAPPING_VERSION) -> None:
        self.client = client
        self.mapping = mapping

    def history(
        self,
        entity: str,
        *,
        basis: Basis,
        as_of: datetime,
        metrics: Sequence[str] | None = None,
        periods: int | None = None,
    ) -> FundamentalsFrame:
        rows = self.client.query(
            STANDARDIZED_SQL,
            parameters={
                "entity": UUID(entity),
                "mapping": self.mapping,
                "basis": basis,
                "as_of": as_of,
            },
        ).result_rows
        versions: list[StandardizedFact] = []
        for filing, tag, statement, start, end, value, currency, context, _dims, known in rows:
            if metrics is not None and tag not in metrics:
                continue
            meta = json.loads(context or "{}")
            versions.append(
                StandardizedFact(
                    entity=entity,
                    metric=tag,
                    basis=basis,
                    period_end=end,
                    period_start=start,
                    value=Decimal(value),
                    unit=meta.get("unit", "currency"),
                    currency=_text(currency) or None if currency else None,
                    statement=statement,
                    fiscal_year=meta.get("fy"),
                    fiscal_quarter=meta.get("fq"),
                    method=meta.get("method", "reported"),
                    source_tags=tuple(meta.get("tags", ())),
                    filing=str(filing),
                    as_of=_utc(known),
                )
            )
        values = known_at(versions, as_of)
        if periods is not None:
            keep: set[date] = set(sorted({v.period_end for v in values})[-periods:])
            values = [v for v in values if v.period_end in keep]
        return FundamentalsFrame(entity, basis, as_of, tuple(values))


WATCHLIST_ROW_SQL = (
    "SELECT active, note, added_by, added_at, updated_at FROM research.coverage FINAL "
    "WHERE listing_id = {listing:UUID} AND reason = 'watchlist'"
)
HELD_SQL = "SELECT count() FROM research.owned_listings WHERE listing_id = {listing:UUID}"


class CoverageStore:
    """Watchlist rows of ``research.coverage`` (holdings come from the broker snapshots).

    Removing is a new version with ``active = false``; the first ``added_at`` is kept, so
    the row records when a name was first watched and when it last changed.
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    def watchlist_entry(self, listing_id: UUID) -> dict[str, Any] | None:
        rows = self.client.query(WATCHLIST_ROW_SQL, parameters={"listing": listing_id}).result_rows
        if not rows:
            return None
        active, note, added_by, added_at, updated_at = rows[0]
        return {
            "active": bool(active),
            "note": note,
            "added_by": added_by,
            "added_at": _utc(added_at),
            "updated_at": _utc(updated_at),
        }

    def is_held(self, listing_id: UUID) -> bool:
        rows = self.client.query(HELD_SQL, parameters={"listing": listing_id}).result_rows
        return bool(rows and rows[0][0])

    def set_watchlist(
        self,
        listing_id: UUID,
        *,
        entity_id: UUID | None,
        active: bool,
        note: str = "",
        added_by: str = "hub",
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        current = self.watchlist_entry(listing_id)
        row = {
            "listing_id": listing_id,
            "entity_id": entity_id,
            "reason": "watchlist",
            "active": active,
            "note": note if active else (current or {}).get("note", ""),
            "added_by": added_by if current is None else current["added_by"],
            "added_at": now if current is None else current["added_at"],
            "updated_at": now,
            "version": _version(now),
        }
        columns = list(row)
        self.client.insert("research.coverage", [[row[c] for c in columns]], column_names=columns)
        return {k: row[k] for k in ("active", "note", "added_by", "added_at", "updated_at")}


class ClickHouseCoverageReader(CoverageReader):
    def __init__(self, client: Any) -> None:
        self.client = client

    def _rows(self, sql: str, reason: str, **params: Any) -> list[CoverageMember]:
        return [
            CoverageMember(
                listing_id=str(listing),
                entity_id=None if entity is None else str(entity),
                symbol=str(symbol),
                country_code=_text(country),
                reasons=(reason,),
            )
            for listing, entity, symbol, country in self.client.query(
                sql, parameters=params
            ).result_rows
        ]

    def members(self, policy: CoveragePolicy) -> list[CoverageMember]:
        rows: list[CoverageMember] = []
        if "holding" in policy.reasons:
            rows += self._rows(HOLDINGS_SQL, "holding")
        if "watchlist" in policy.reasons:
            rows += self._rows(WATCHLIST_SQL, "watchlist")
        for universe in policy.universes:
            rows += self._rows(UNIVERSE_SQL, f"universe:{universe}", universe=universe)
        return merge_members(rows)


__all__ = [
    "DATASET",
    "STANDARD",
    "ClickHouseCoverageReader",
    "ClickHouseFundamentalsReader",
    "CoverageStore",
    "FundamentalsStore",
    "standardized_row",
    "stored_unit",
]
