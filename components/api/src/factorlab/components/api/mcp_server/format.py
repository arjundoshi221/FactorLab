"""Compact text rendering for tool results, bounded so one call cannot flood the context."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel

MAX_OUTPUT_BYTES = 32 * 1024
MAX_CELL_CHARS = 300


def cell(value: Any) -> str:
    """One value as plain text: no quoting, newlines escaped, long text cut."""

    if value is None:
        text = "NULL"
    elif isinstance(value, bytes):
        text = value.rstrip(b"\0").decode("utf-8", "replace")
    elif isinstance(value, datetime):
        text = value.isoformat()
    elif isinstance(value, (date, Decimal, UUID)):
        text = str(value)
    elif isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, default=str, separators=(",", ":"))
    else:
        text = str(value)
    text = text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
    if len(text) > MAX_CELL_CHARS:
        text = text[: MAX_CELL_CHARS - 1] + "…"
    return text


def table(
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    truncated: bool = False,
    stats: Mapping[str, Any] | None = None,
    note: str | None = None,
) -> str:
    """Tab-separated header and rows, then a one-line footer with counts and cost."""

    lines = ["\t".join(columns)]
    used = len(lines[0].encode("utf-8")) + 1
    shown = 0
    cut_for_size = False
    for row in rows:
        line = "\t".join(cell(value) for value in row)
        size = len(line.encode("utf-8")) + 1
        if used + size > MAX_OUTPUT_BYTES - 400:
            cut_for_size = True
            break
        lines.append(line)
        used += size
        shown += 1
    footer = [f"{shown} row{'s' if shown != 1 else ''}"]
    if truncated or cut_for_size:
        footer.append(
            "more rows exist (output cut at "
            + ("the 32 KB response limit" if cut_for_size else "max_rows")
            + "); aggregate or filter further"
        )
    for key, value in (stats or {}).items():
        footer.append(f"{key}={value}")
    if note:
        footer.append(note)
    lines.append("-- " + "; ".join(footer))
    return "\n".join(lines)


def records(items: Sequence[Mapping[str, Any]], **kwargs: Any) -> str:
    """Render a list of dicts as a table, columns from the first item's keys."""

    if not items:
        return table([], [], **kwargs)
    columns = list(items[0].keys())
    return table(columns, [[item.get(column) for column in columns] for item in items], **kwargs)


def model(value: BaseModel | Mapping[str, Any], *, exclude: set[str] | None = None) -> str:
    """Compact JSON for a structured response, cut to the response limit."""

    data = value.model_dump(mode="json", exclude=exclude) if isinstance(value, BaseModel) else value
    text = json.dumps(data, default=_json_default, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode("utf-8")) > MAX_OUTPUT_BYTES:
        text = text.encode("utf-8")[: MAX_OUTPUT_BYTES - 80].decode("utf-8", "ignore")
        text += "… [cut at the 32 KB response limit; narrow the request]"
    return text


def _json_default(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        return value.rstrip(b"\0").decode("utf-8", "replace")
    return str(value)
