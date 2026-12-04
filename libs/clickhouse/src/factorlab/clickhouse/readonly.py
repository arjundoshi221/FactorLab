"""Conservative validation for read-only SQL written by people or LLMs.

The server-side ``readonly`` setting (and, for the MCP server, the ``mcp_reader``
profile's constraints) is the actual write barrier. This scan keeps multi-statement
input and ``FORMAT``/``SETTINGS``/``INTO OUTFILE`` overrides out before a query is sent,
so callers control the output format and resource limits.
"""

from __future__ import annotations

import re

MAX_SQL_BYTES = 64 * 1024

FORBIDDEN_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "ALTER",
    "DROP",
    "CREATE",
    "TRUNCATE",
    "OPTIMIZE",
    "SYSTEM",
    "GRANT",
    "REVOKE",
    "ATTACH",
    "DETACH",
    "RENAME",
    "SET",
    "SETTINGS",
    "FORMAT",
    "INTO",
    "OUTFILE",
    "KILL",
    "EXPLAIN",
)
# SYSTEM is a statement keyword, but `system.<table>` names a database: allow the latter
# (the server's grants decide which system tables are readable).
_FORBIDDEN = re.compile(
    r"\b(?:"
    + "|".join(k if k != "SYSTEM" else r"SYSTEM(?!\s*\.)" for k in FORBIDDEN_KEYWORDS)
    + r")\b",
    re.IGNORECASE,
)


class UnsafeQueryError(ValueError):
    """The SQL is not a single plain SELECT/WITH query; the message is safe to show."""


def _mask_literals_and_comments(sql: str) -> str:
    """Replace string literals, quoted identifiers and comments with a space."""

    masked: list[str] = []
    i = 0
    while i < len(sql):
        char = sql[i]
        if char in ("'", '"', "`"):
            quote = char
            masked.append(" ")
            i += 1
            while i < len(sql):
                if sql[i] == "\\":
                    i += 2
                elif sql[i] == quote:
                    if i + 1 < len(sql) and sql[i + 1] == quote:
                        i += 2
                    else:
                        i += 1
                        break
                else:
                    i += 1
            else:
                raise UnsafeQueryError("Unterminated SQL string or identifier")
        elif sql.startswith("--", i) or sql.startswith("#", i):
            end = sql.find("\n", i)
            i = len(sql) if end < 0 else end
            masked.append(" ")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise UnsafeQueryError("Unterminated SQL comment")
            i = end + 2
            masked.append(" ")
        else:
            masked.append(char)
            i += 1
    return "".join(masked).strip()


def validate_select(sql: str) -> str:
    """Return ``sql`` without a trailing semicolon if it is one SELECT/WITH query.

    Raises :class:`UnsafeQueryError` for empty or oversized input, several
    statements, anything that is not a SELECT/WITH query, or a disallowed keyword
    outside string literals and comments.
    """

    if not sql.strip() or len(sql.encode("utf-8")) > MAX_SQL_BYTES:
        raise UnsafeQueryError("SQL must be nonempty and at most 64 KB")
    visible = _mask_literals_and_comments(sql)
    if visible.endswith(";") and sql.rstrip().endswith(";"):
        visible = visible[:-1].strip()
        sql = sql.rstrip()[:-1].rstrip()
    if ";" in visible or not re.match(r"^(SELECT|WITH)\b", visible, re.IGNORECASE):
        raise UnsafeQueryError("Only one SELECT or WITH query is allowed")
    if re.match(r"^WITH\b", visible, re.IGNORECASE) and not re.search(
        r"\bSELECT\b", visible, re.IGNORECASE
    ):
        raise UnsafeQueryError("WITH query must contain SELECT")
    if _FORBIDDEN.search(visible):
        raise UnsafeQueryError("Query contains a disallowed SQL keyword")
    return sql
