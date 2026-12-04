"""Point-in-time standardized history for one entity (F-052).

Replays an entity's reported facts in acceptance order. At every acceptance moment it
maps the facts known so far (the latest version of each reported value) and records
each canonical value that is new or changed, stamped with that moment. The result is
the full knowledge history: what a model would have seen on any date, restatements
included, with no look-ahead.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime

from factorlab.fundamentals.mapper import ConceptMapper
from factorlab.fundamentals.model import Basis, ReportedFact, StandardizedFact

# One reported value regardless of filing: (tag, unit, period_start, period_end).
_FactKey = tuple[str, str, date | None, date]
_ValueKey = tuple[str, str, Basis, date | None, date]


def latest_known(facts: Sequence[ReportedFact], as_of: datetime) -> list[ReportedFact]:
    """The latest version of each reported value accepted at or before ``as_of``."""
    latest: dict[_FactKey, ReportedFact] = {}
    for f in facts:
        if f.accepted_at > as_of:
            continue
        key = (f.tag, f.unit, f.period_start, f.period_end)
        current = latest.get(key)
        if current is None or (f.accepted_at, f.filing) >= (current.accepted_at, current.filing):
            latest[key] = f
    return list(latest.values())


def standardize_history(
    facts: Sequence[ReportedFact],
    mapper: ConceptMapper,
    *,
    emit_after: datetime | None = None,
) -> list[StandardizedFact]:
    """Every canonical value with the moment it became known or changed.

    ``emit_after`` limits the output to versions known after that moment (the history
    before it is still replayed, so the comparison base is correct).
    """
    by_moment: dict[datetime, list[ReportedFact]] = defaultdict(list)
    for f in facts:
        by_moment[f.accepted_at].append(f)
    latest: dict[_FactKey, ReportedFact] = {}
    previous: dict[_ValueKey, StandardizedFact] = {}
    out: list[StandardizedFact] = []
    for moment in sorted(by_moment):
        for f in by_moment[moment]:
            key = (f.tag, f.unit, f.period_start, f.period_end)
            current = latest.get(key)
            if current is None or (f.accepted_at, f.filing) >= (
                current.accepted_at,
                current.filing,
            ):
                latest[key] = f
        current_values = {s.key: s for s in mapper.map(list(latest.values()))}
        if emit_after is None or moment > emit_after:
            for key, value in current_values.items():
                before = previous.get(key)
                # A fiscal label learned later (the first 10-K fixes the fiscal calendar)
                # is new knowledge too, so earlier quarters get their FY/Q labels.
                if before is None or (before.value, before.fiscal_year, before.fiscal_quarter) != (
                    value.value,
                    value.fiscal_year,
                    value.fiscal_quarter,
                ):
                    out.append(replace(value, as_of=moment))
        previous = current_values
    return out


def as_of(history: Sequence[StandardizedFact], moment: datetime) -> list[StandardizedFact]:
    """The value of every key as known at ``moment`` (argMax of as_of <= moment)."""
    best: dict[_ValueKey, StandardizedFact] = {}
    for value in history:
        if value.as_of > moment:
            continue
        current = best.get(value.key)
        if current is None or value.as_of >= current.as_of:
            best[value.key] = value
    return sorted(best.values(), key=lambda v: (v.metric, v.basis, v.period_end))


__all__ = ["as_of", "latest_known", "standardize_history"]
