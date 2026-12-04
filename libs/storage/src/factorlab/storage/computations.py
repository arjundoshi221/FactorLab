"""``derived.computations`` lineage for scheduled computations (indexes, fundamentals).

One ``running`` row when a run starts and a terminal row (same ``computation_id``,
newer ``version``) when it ends, so a run's inputs, parameters and outcome are on
record next to what it wrote.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from factorlab.storage.clickhouse import _version


class ComputationLog:
    """Mixin: needs ``client``; subclasses set ``input_query`` (what the run reads)."""

    client: Any
    input_query: str = ""
    _started: tuple[UUID, str, str, str, datetime]

    def _computation_row(
        self, *, input_rows: int, rows: int, status: str, error: str | None, now: datetime
    ) -> dict[str, Any]:
        computation_id, dataset, code_version, text, started = self._started
        return {
            "computation_id": computation_id,
            "dataset": dataset,
            "code_version": code_version,
            "input_query": self.input_query,
            "input_hash": hashlib.sha256(text.encode()).hexdigest(),
            "input_row_count": input_rows,
            "parameters": text,
            "row_count": rows,
            "started_at": started,
            "completed_at": None if status == "running" else now,
            "status": status,
            "error": error,
            "version": _version(now),
            "ingested_at": now,
        }

    def start_computation(
        self, *, dataset: str, code_version: str, parameters: dict[str, Any]
    ) -> UUID:
        computation_id = uuid4()
        now = datetime.now(UTC)
        text = json.dumps(parameters, sort_keys=True, default=str)
        self._started = (computation_id, dataset, code_version, text, now)
        self._insert(
            "derived.computations",
            [self._computation_row(input_rows=0, rows=0, status="running", error=None, now=now)],
        )
        return computation_id

    def finish_computation(
        self, *, input_rows: int, rows: int, status: str, error: str | None = None
    ) -> None:
        now = datetime.now(UTC)
        self._insert(
            "derived.computations",
            [
                self._computation_row(
                    input_rows=input_rows, rows=rows, status=status, error=error, now=now
                )
            ],
        )

    def _insert(self, table: str, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        columns = list(records[0])
        self.client.insert(
            table, [[row[c] for c in columns] for row in records], column_names=columns
        )


__all__ = ["ComputationLog"]
