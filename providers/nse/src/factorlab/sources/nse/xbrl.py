"""Parse an NSE/SEBI financial-results XBRL instance (ADR-0021).

Listed companies file results in a flat XBRL instance: SEBI's ``in-capmkt`` taxonomy for
Integrated Filings (from Q4 FY25) and BSE's ``in-bse-fin`` taxonomy before that, with the
same element names. Filing metadata are facts too (``ISIN``,
``NatureOfReportStandaloneConsolidated``, ``DateOfEndOfReportingPeriod``...).

Kept: numeric facts on a plain context (an entity plus a duration or instant). Facts on a
dimensional context (``xbrldi:explicitMember``: segments, expense breakdowns) are skipped,
as EDGAR's company facts skip dimensions. Values are as filed: SEBI instances carry
absolute rupees with ``decimals`` saying how they were rounded (-7 = to the crore).

Standard library only (``xml.etree``); the parser never resolves external entities.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
_UNITS = {"iso4217:INR": "INR", "xbrli:pure": "pure", "xbrli:shares": "shares"}


class XbrlError(ValueError):
    """The document is not a usable XBRL instance."""


@dataclass(frozen=True, slots=True)
class Context:
    period_start: date | None
    period_end: date
    dimensional: bool


@dataclass(frozen=True, slots=True)
class Fact:
    tag: str
    period_start: date | None
    period_end: date
    value: Decimal
    unit: str
    decimals: str | None


@dataclass(frozen=True, slots=True)
class Instance:
    """A parsed instance: text metadata facts by tag, and the numeric facts."""

    metadata: Mapping[str, str]
    facts: tuple[Fact, ...]

    def meta(self, tag: str) -> str | None:
        value = self.metadata.get(tag)
        return value.strip() if value and value.strip() else None

    def meta_date(self, tag: str) -> date | None:
        value = self.meta(tag)
        try:
            return date.fromisoformat(value) if value else None
        except ValueError:
            return None

    @property
    def consolidated(self) -> bool | None:
        nature = (self.meta("NatureOfReportStandaloneConsolidated") or "").lower()
        if nature.startswith("consolidated"):
            return True
        if nature.startswith("standalone"):
            return False
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _date(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text.strip()) if text else None
    except ValueError:
        return None


def _contexts(root: ET.Element) -> dict[str, Context]:
    out: dict[str, Context] = {}
    for ctx in root.iter(f"{{{XBRLI}}}context"):
        cid = ctx.get("id")
        period = ctx.find(f"{{{XBRLI}}}period")
        if not cid or period is None:
            continue
        instant = _date(period.findtext(f"{{{XBRLI}}}instant"))
        start = _date(period.findtext(f"{{{XBRLI}}}startDate"))
        end = _date(period.findtext(f"{{{XBRLI}}}endDate"))
        dimensional = any(True for _ in ctx.iter(f"{{{XBRLDI}}}explicitMember")) or any(
            True for _ in ctx.iter(f"{{{XBRLDI}}}typedMember")
        )
        if instant is not None:
            out[cid] = Context(None, instant, dimensional)
        elif end is not None and (start is None or start <= end):
            out[cid] = Context(start, end, dimensional)
    return out


def _units(root: ET.Element) -> dict[str, str]:
    out: dict[str, str] = {}
    for unit in root.iter(f"{{{XBRLI}}}unit"):
        uid = unit.get("id")
        if not uid:
            continue
        measures = [m.text.strip() for m in unit.iter(f"{{{XBRLI}}}measure") if m.text]
        divide = unit.find(f"{{{XBRLI}}}divide")
        if divide is not None and len(measures) == 2:
            num, den = (_UNITS.get(m, m.split(":")[-1]) for m in measures)
            out[uid] = f"{num}/{den}"
        elif len(measures) == 1:
            out[uid] = _UNITS.get(measures[0], measures[0].split(":")[-1])
    return out


def parse(document: str | bytes) -> Instance:
    """Parse one instance. Raises :class:`XbrlError` when it is not one."""
    body = document.encode() if isinstance(document, str) else document
    if b"<!DOCTYPE" in body[:2048] or b"<!ENTITY" in body[:4096]:
        raise XbrlError("DTDs and entities are not accepted")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise XbrlError(f"not XML: {exc}") from exc
    if root.tag != f"{{{XBRLI}}}xbrl":
        raise XbrlError(f"root element is {root.tag}, not xbrli:xbrl")
    contexts, units = _contexts(root), _units(root)
    metadata: dict[str, str] = {}
    facts: dict[tuple[str, date | None, date, str], Fact] = {}
    for element in root:
        ref = element.get("contextRef")
        if not ref or element.tag.startswith(f"{{{XBRLI}}}"):
            continue
        tag, text = _local(element.tag), (element.text or "").strip()
        unit_ref = element.get("unitRef")
        if unit_ref is None:
            if text and tag not in metadata:
                metadata[tag] = text
            continue
        ctx, unit = contexts.get(ref), units.get(unit_ref)
        if ctx is None or unit is None or ctx.dimensional or not text:
            continue
        if element.get("{http://www.w3.org/2001/XMLSchema-instance}nil") == "true":
            continue
        try:
            value = Decimal(text)
        except InvalidOperation:
            continue
        if not value.is_finite():
            continue
        key = (tag, ctx.period_start, ctx.period_end, unit)
        facts.setdefault(
            key, Fact(tag, ctx.period_start, ctx.period_end, value, unit, element.get("decimals"))
        )
    ordered = sorted(
        facts.values(), key=lambda f: (f.tag, f.period_end, str(f.period_start), f.unit)
    )
    return Instance(metadata, tuple(ordered))


__all__ = ["Context", "Fact", "Instance", "XbrlError", "parse"]
