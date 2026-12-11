"""ClickHouse sinks for ``fundamentals.earnings_events`` and ``fundamentals.estimates`` (F-053).

Both tables are append-only snapshots (docs/architecture/06, forward Wave 19). Issuers
resolve exactly as for ``fundamentals.filings`` (``cik`` alias, else the ticker hint's
listing), through :meth:`FundamentalsSinkMixin._issuers`.

A row is written only when it says something new: every value it states is compared with
the source's merged last state for the same key (per value, the newest non-empty stored
one; :func:`~factorlab.ingest.datasets.earnings.says_nothing_new`). An unchanged daily
fetch therefore writes nothing, and the stored rows are the revision history.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from factorlab.ingest.datasets import EntityRef, WriteResult
from factorlab.ingest.datasets.earnings import (
    ESTIMATE_VALUES,
    EVENT_VALUES,
    EarningsEventRecord,
    EstimateRecord,
    merged,
    says_nothing_new,
    snapshot_key,
    snapshot_values,
)
from factorlab.ingest.provider import Provenance
from factorlab.storage.clickhouse import _decimal, _version  # pyright: ignore[reportPrivateUsage]

EVENTS = "fundamentals.earnings_events"
ESTIMATES = "fundamentals.estimates"
# Record field -> stored column, where the names differ.
COLUMN = {"currency": "currency_code"}
EVENT_KEY_COLUMNS = ("event_key",)
ESTIMATE_KEY_COLUMNS = (
    "metric",
    "estimate_kind",
    "bucket",
    "fiscal_year",
    "fiscal_period",
    "period_end",
    "broker",
    "analyst",
)
STATE_SQL = (
    "SELECT entity_id, {columns} FROM {table} FINAL "
    "WHERE source = {{source:String}} AND entity_id IN {{entities:Array(UUID)}} "
    "ORDER BY observed_at"
)


def _plain(value: Any) -> Any:
    """A stored value as the record would state it (FixedString bytes -> text)."""
    if isinstance(value, bytes):
        return value.decode("utf-8").strip(chr(0)) or None
    return value


def _merge(state: dict[str, object], stored: dict[str, Any]) -> None:
    for name, value in stored.items():
        value = _plain(value)
        if value is not None and value != "unknown":
            state[name] = value


class EarningsSinkMixin:
    """Mixed into ``ClickHouseSinks``; relies on ``client``, ``_issuers``, ``_insert``."""

    client: Any

    if TYPE_CHECKING:
        # Provided by FundamentalsSinkMixin in ClickHouseSinks.
        def _issuers(
            self, rows: Sequence[Any], provenance: Provenance
        ) -> dict[EntityRef, UUID]: ...

    def _snapshot_state(
        self,
        table: str,
        key_columns: Sequence[str],
        values: Sequence[str],
        source: str,
        entities: Sequence[UUID],
    ) -> dict[tuple[Any, ...], dict[str, object]]:
        """(entity, key...) -> merged last stated values of this source."""
        if not entities:
            return {}
        stored = [COLUMN.get(v, v) for v in values]
        sql = STATE_SQL.format(columns=", ".join([*key_columns, *stored]), table=table)
        rows = self.client.query(
            sql,
            parameters={"source": source, "entities": sorted(set(entities), key=str)},
        ).result_rows
        state: dict[tuple[Any, ...], dict[str, object]] = {}
        width = len(key_columns)
        for entity, *rest in rows:
            key = (entity, *(_plain(k) if k is not None else None for k in rest[:width]))
            _merge(state.setdefault(key, {}), dict(zip(values, rest[width:], strict=True)))
        return state

    def _write_snapshots(
        self,
        table: str,
        rows: Sequence[EarningsEventRecord] | Sequence[EstimateRecord],
        provenance: Provenance,
        key_columns: Sequence[str],
        values: Sequence[str],
        to_row: Any,
    ) -> WriteResult:
        self._check_lineage(provenance)  # type: ignore[attr-defined]
        entities = self._issuers(rows, provenance)
        state = self._snapshot_state(
            table, key_columns, values, provenance.source, list(entities.values())
        )
        now = datetime.now(UTC)
        out: list[dict[str, Any]] = []
        unresolved: list[EntityRef] = []
        unchanged = 0
        for row in rows:
            entity = entities.get(row.issuer)
            if entity is None:
                unresolved.append(row.issuer)
                continue
            key = (entity, *snapshot_key(row))
            if says_nothing_new(state.get(key), row):
                unchanged += 1
                continue
            full = merged(state.get(key), row)
            state.setdefault(key, {}).update(snapshot_values(row))
            out.append(
                {
                    **to_row(full),
                    "entity_id": entity,
                    "observed_at": row.observed_at,
                    "source": provenance.source,
                    "raw_id": provenance.raw_id,
                    "as_of_time": provenance.as_of_time,
                    "ingested_at": now,
                    "version": _version(now),
                }
            )
        self._insert(table, out)  # type: ignore[attr-defined]
        if unresolved:
            self._park_entities(  # type: ignore[attr-defined]
                provenance, unresolved, "issuer has no entity: add a cik alias or a ticker hint"
            )
        return WriteResult(len(out), len(unresolved), len(out) + unchanged)

    def write_earnings_events(
        self, rows: Sequence[EarningsEventRecord], *, provenance: Provenance
    ) -> WriteResult:
        return self._write_snapshots(
            EVENTS, rows, provenance, EVENT_KEY_COLUMNS, EVENT_VALUES, event_row
        )

    def write_estimates(
        self, rows: Sequence[EstimateRecord], *, provenance: Provenance
    ) -> WriteResult:
        return self._write_snapshots(
            ESTIMATES, rows, provenance, ESTIMATE_KEY_COLUMNS, ESTIMATE_VALUES, estimate_row
        )


def _money(value: Decimal | None) -> Decimal | None:
    return None if value is None else _decimal(value, 4)


def event_row(row: EarningsEventRecord) -> dict[str, Any]:
    return {
        "event_key": row.event_key,
        "status": row.status,
        "report_date": row.report_date,
        "report_time": row.report_time,
        "fiscal_year": row.fiscal_year,
        "fiscal_quarter": row.fiscal_quarter,
        "period_end": row.period_end,
        "eps_actual": _money(row.eps_actual),
        "eps_estimate": _money(row.eps_estimate),
        "revenue_actual": _money(row.revenue_actual),
        "revenue_estimate": _money(row.revenue_estimate),
        "eps_basis": row.eps_basis,
        "currency_code": row.currency,
        "accession_number": row.accession_number,
    }


def estimate_row(row: EstimateRecord) -> dict[str, Any]:
    return {
        "metric": row.metric,
        "estimate_kind": row.kind,
        "bucket": row.bucket,
        "basis": row.basis,
        "fiscal_year": row.fiscal_year or 0,
        "fiscal_period": row.fiscal_period or "",
        "period_end": row.period_end,
        "value": _decimal(row.value, 4),
        "currency_code": row.currency,
        "analyst_count": row.analyst_count,
        "broker": row.broker,
        "analyst": row.analyst,
        "document_id": None,
    }


__all__ = ["ESTIMATES", "EVENTS", "EarningsSinkMixin", "estimate_row", "event_row"]
