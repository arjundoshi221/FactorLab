"""Bounded, read-only query execution for the MCP tools.

Three layers keep LLM-written SQL safe: ``validate_select`` (one SELECT/WITH, no
``SETTINGS``/``FORMAT``/writes), the per-query settings below, and the server-side
``mcp_reader`` profile whose constraints cap memory, time and scan size even if the
first two were bypassed. Every query carries ``log_comment='mcp:<tool>:<caller>'`` so it
can be audited in ``system.query_log``.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from factorlab.clickhouse import UnsafeQueryError, validate_select

MAX_ROWS = 1000
DEFAULT_ROWS = 200
MAX_ERROR_CHARS = 600
_CALLER_SAFE = re.compile(r"[^A-Za-z0-9@._+-]")
_CLICKHOUSE_LIMIT_CODES = {"158", "159", "160", "241", "307", "396"}


class QueryRejected(Exception):
    """A query was refused or failed; the message is safe and useful to show the model."""


def log_comment(tool: str, caller: str) -> str:
    return f"mcp:{tool}:{_CALLER_SAFE.sub('_', caller)[:120] or 'unknown'}"


def query_settings(tool: str, caller: str, *, max_rows: int) -> dict[str, Any]:
    """Per-query limits; the ``mcp_reader`` profile constraints are the hard ceiling."""

    return {
        "readonly": 2,
        "max_execution_time": 30,
        "max_result_rows": max_rows + 1,  # one extra row tells us the result was cut
        "result_overflow_mode": "break",
        "max_result_bytes": 4_000_000,
        "max_rows_to_read": 500_000_000,
        "max_bytes_to_read": 4_000_000_000,
        "read_overflow_mode": "throw",
        "max_memory_usage": 500_000_000,
        "max_threads": 4,
        "log_comment": log_comment(tool, caller),
    }


def database_error(exc: Exception) -> QueryRejected:
    """Turn a ClickHouse failure into a short message the model can act on."""

    message = str(exc)
    code = re.search(r"Code:\s*(\d+)", message)
    if code and code.group(1) in _CLICKHOUSE_LIMIT_CODES:
        return QueryRejected(
            "ClickHouse stopped the query at a resource limit (time, rows read, bytes read or "
            "memory). Add a listing_id / country_code and a time-range filter on the table's "
            "sorting key, aggregate instead of listing raw rows, or check it with estimate_query."
        )
    exception = re.search(
        r"(Code:\s*\d+\.\s*DB::Exception:.*?)(?:\(version|\Z)", message, re.DOTALL
    )
    text = (exception.group(1) if exception else message).strip()
    text = re.sub(r"\s+", " ", text)
    if len(text) > MAX_ERROR_CHARS:
        text = text[: MAX_ERROR_CHARS - 1] + "…"
    return QueryRejected(f"ClickHouse error: {text}" if text else "ClickHouse query failed.")


@dataclass
class QueryResult:
    columns: list[str]
    types: list[str]
    rows: list[tuple[Any, ...]]
    truncated: bool
    stats: dict[str, Any] = field(default_factory=dict)


class QueryRunner:
    """Run validated SELECTs with limits, at most ``slots`` at a time."""

    def __init__(self, client: Any, *, slots: int = 2) -> None:
        self.client = client
        self._slots = threading.BoundedSemaphore(slots)

    def validate(self, sql: str) -> str:
        try:
            return validate_select(sql)
        except UnsafeQueryError as exc:
            raise QueryRejected(str(exc)) from exc

    def run(
        self,
        sql: str,
        *,
        tool: str,
        caller: str,
        max_rows: int = DEFAULT_ROWS,
        parameters: dict[str, Any] | None = None,
        validate: bool = True,
    ) -> QueryResult:
        if validate:
            sql = self.validate(sql)
        max_rows = max(1, min(int(max_rows), MAX_ROWS))
        if not self._slots.acquire(timeout=10):
            raise QueryRejected("Two queries are already running; try again in a few seconds.")
        started = time.monotonic()
        try:
            result = self.client.query(
                sql,
                parameters=parameters or {},
                settings=query_settings(tool, caller, max_rows=max_rows),
            )
        except Exception as exc:
            raise database_error(exc) from exc
        finally:
            self._slots.release()
        rows = [tuple(row) for row in result.result_rows]
        summary = getattr(result, "summary", None) or {}
        stats = {
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "rows_read": _int(summary.get("read_rows")),
            "bytes_read": _int(summary.get("read_bytes")),
        }
        return QueryResult(
            columns=list(result.column_names),
            types=[getattr(t, "name", str(t)) for t in getattr(result, "column_types", ())],
            rows=rows[:max_rows],
            truncated=len(rows) > max_rows,
            stats={key: value for key, value in stats.items() if value is not None},
        )


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
