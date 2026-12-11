"""ClickHouse sinks for ``fundamentals.shareholding`` and ``ref.corporate_actions`` (F-056).

Both are idempotent upserts keyed by what the source states, so a refetch rewrites the
same keys and the ReplacingMergeTree keeps one row:

- shareholding rows key on (issuer, period end, category, source, ``observed_at``), the
  exchange's dissemination time: a revised pattern is a new row, never an overwrite
  (forward wave 20). Issuers resolve as for ``fundamentals.filings`` (alias, else the
  ticker hint's listing), through :meth:`FundamentalsSinkMixin._issuers`;
- corporate actions key on (security, ex-date, ``action_id``), the id minted from the
  security and the source's ``action_key``. The security is the ISIN's listing on the
  hint's exchange (:class:`IdentityResolver`); an unknown one is parked.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from factorlab.ingest.datasets import EntityRef, InstrumentRef, WriteResult
from factorlab.ingest.datasets.corporate_actions import CorporateActionRecord
from factorlab.ingest.datasets.shareholding import ShareholdingRecord
from factorlab.ingest.provider import Provenance
from factorlab.storage.canonical_ids import corporate_action_id
from factorlab.storage.clickhouse import _decimal, _version  # pyright: ignore[reportPrivateUsage]
from factorlab.storage.sinks.identity import IdentityResolver

SHAREHOLDING = "fundamentals.shareholding_patterns"
CORPORATE_ACTIONS = "ref.corporate_actions"


class CompanyEventsSinkMixin:
    """Mixed into ``ClickHouseSinks``; relies on ``client``, ``_issuers``, ``_insert``."""

    client: Any

    if TYPE_CHECKING:

        def _issuers(
            self, rows: Sequence[Any], provenance: Provenance
        ) -> dict[EntityRef, UUID]: ...
        def _check_lineage(self, provenance: Provenance) -> None: ...
        def _insert(self, table: str, records: list[dict[str, Any]]) -> None: ...
        def _park(
            self, provenance: Provenance, refs: Sequence[InstrumentRef], reason: str
        ) -> None: ...
        def _park_entities(
            self, provenance: Provenance, refs: Sequence[EntityRef], reason: str
        ) -> None: ...

    def write_shareholding(
        self, rows: Sequence[ShareholdingRecord], *, provenance: Provenance
    ) -> WriteResult:
        self._check_lineage(provenance)
        entities = self._issuers(rows, provenance)
        now = datetime.now(UTC)
        out: list[dict[str, Any]] = []
        unresolved: list[EntityRef] = []
        for row in rows:
            entity = entities.get(row.issuer)
            if entity is None:
                unresolved.append(row.issuer)
                continue
            out.append(
                {
                    "entity_id": entity,
                    "period_end": row.period_end,
                    "category": row.category,
                    "percent": None if row.percent is None else _decimal(row.percent, 4),
                    "shares": None if row.shares is None else _decimal(row.shares, 0),
                    "holders": row.holders,
                    "pledged_percent": (
                        None if row.pledged_percent is None else _decimal(row.pledged_percent, 4)
                    ),
                    "filing_key": row.filing_key,
                    "revised": row.revised,
                    "observed_at": row.observed_at,
                    "source": provenance.source,
                    "raw_id": provenance.raw_id,
                    "as_of_time": provenance.as_of_time,
                    "ingested_at": now,
                    "version": _version(now),
                }
            )
        self._insert(SHAREHOLDING, out)
        if unresolved:
            self._park_entities(
                provenance, unresolved, "issuer has no entity: add an isin alias or a ticker hint"
            )
        return WriteResult(len(out), len(unresolved), len(out))

    def write_corporate_actions(
        self, rows: Sequence[CorporateActionRecord], *, provenance: Provenance
    ) -> WriteResult:
        self._check_lineage(provenance)
        listings = IdentityResolver(self.client).listings({row.security for row in rows})
        now = datetime.now(UTC)
        out: list[dict[str, Any]] = []
        unresolved: list[InstrumentRef] = []
        for row in rows:
            identity = listings.get(row.security)
            if identity is None:
                unresolved.append(row.security)
                continue
            out.append(
                {
                    "action_id": corporate_action_id(identity.security_id, row.action_key),
                    "security_id": identity.security_id,
                    "listing_id": None,
                    "action_type": row.action_type,
                    "announcement_date": row.announcement_date,
                    "ex_date": row.ex_date,
                    "record_date": row.record_date,
                    "payable_date": row.payable_date,
                    "effective_date": row.ex_date,
                    "split_from": row.split_from,
                    "split_to": row.split_to,
                    "cash_amount": (
                        None if row.cash_amount is None else _decimal(row.cash_amount, 6)
                    ),
                    "currency_code": row.currency,
                    "old_symbol": None,
                    "new_symbol": None,
                    "notes": row.notes,
                    "source": provenance.source,
                    "raw_id": provenance.raw_id,
                    "as_of_time": provenance.as_of_time,
                    "ingested_at": now,
                    "version": _version(now),
                }
            )
        self._insert(CORPORATE_ACTIONS, out)
        if unresolved:
            self._park(
                provenance,
                list(dict.fromkeys(unresolved)),
                "corporate action for an unknown security: list it first",
            )
        return WriteResult(len(out), len(unresolved), len(out))


__all__ = ["CORPORATE_ACTIONS", "SHAREHOLDING", "CompanyEventsSinkMixin"]
