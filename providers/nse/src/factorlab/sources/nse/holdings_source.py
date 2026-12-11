"""Shareholding patterns and corporate actions from relayed NSE bundles (F-056, ADR-0021).

``NseShareholding`` reads NSE's shareholding summary (``corporate-share-holdings-master``):
per quarter end, the promoter group's, the public's and the employee benefit trusts'
share of the equity, observed at the exchange's dissemination time. A revised filing is
a second dissemination for the same quarter, so it becomes a second observation.

``NseCorporateActions`` reads ``corporates-corporateActions``. NSE publishes no
announcement time for an action, so ``observed_at`` is the bundle's fetch time. Only the
actions that change what a share is worth or pays are kept: dividends (cash per share),
bonus issues (stored as the equivalent split), face-value sub-divisions and
consolidations (splits), rights issues and demergers (``spinoff``, terms in ``notes``).
A subject may name several actions
("Annual General Meeting/Dividend - Rs 10 Per Share").
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any, ClassVar

from factorlab.ingest.datasets import EntityRef, InstrumentRef
from factorlab.ingest.datasets.corporate_actions import (
    CorporateActionRecord,
    CorporateActionsSource,
)
from factorlab.ingest.datasets.shareholding import ShareholdingRecord, ShareholdingSource
from factorlab.ingest.provider import RawCapture
from factorlab.sources.nse.common import RelayedSource, nse_date, nse_datetime, read_bundle
from factorlab.sources.nse.relay_files import BundleKind, rows

# Summary column -> category.
_CATEGORIES = {
    "pr_and_prgrp": "promoter",
    "public_val": "public",
    "employeeTrusts": "employee_trusts",
}
_RUPEES = r"(?:Rs|Re|INR)\.?\s*"
_DIVIDEND = re.compile(rf"Dividend\s*-?\s*{_RUPEES}(\d+(?:\.\d+)?)", re.IGNORECASE)
_BONUS = re.compile(r"Bonus\s*(\d+)\s*:\s*(\d+)", re.IGNORECASE)
_FACE_VALUE = re.compile(
    rf"From\s+{_RUPEES}([\d.]+)\s*/?-?\s*(?:Per\s+Share\s+)?(?:Each\s+)?To\s+{_RUPEES}([\d.]+)",
    re.IGNORECASE,
)
_RIGHTS = re.compile(r"\bRights\b", re.IGNORECASE)
_DEMERGER = re.compile(r"\b(?:De-?merger|Spin[- ]?off)\b", re.IGNORECASE)


def _percent(value: Any) -> Decimal | None:
    text = str(value if value is not None else "").strip()
    if not text or text == "-":
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if Decimal(0) <= number <= Decimal(100) else None


class NseShareholding(RelayedSource, ShareholdingSource):
    """Quarterly promoter / public / employee-trust holdings for India coverage companies."""

    kind: ClassVar[BundleKind] = "shareholding"

    def normalize(self, capture: RawCapture) -> Sequence[ShareholdingRecord]:
        bundle, isin, hint = read_bundle(capture)
        issuer = EntityRef("isin", isin, "issuer", None)
        out: dict[tuple[Any, ...], ShareholdingRecord] = {}
        for row in rows(bundle.responses.get("master")):
            period_end = nse_date(row.get("date"))
            seen = nse_datetime(row.get("broadcastDate"))
            if period_end is None or seen is None:
                continue
            revised = str(row.get("revisedData") or "").upper() == "Y"
            filing_key = str(row.get("recordId") or "")
            for column, category in _CATEGORIES.items():
                percent = _percent(row.get(column))
                if percent is None:
                    continue
                record = ShareholdingRecord(
                    issuer=issuer,
                    period_end=period_end,
                    category=category,
                    observed_at=seen,
                    percent=percent,
                    filing_key=filing_key,
                    revised=revised,
                    issuer_hint=hint,
                )
                out[period_end, seen, category] = record
        return [out[key] for key in sorted(out)]


def actions_in(subject: str) -> list[tuple[str, dict[str, Any]]]:
    """(action type, fields) for each recognised action a subject names."""
    found: list[tuple[str, dict[str, Any]]] = []
    for match in _DIVIDEND.finditer(subject):
        try:
            found.append(("dividend", {"cash_amount": Decimal(match.group(1).rstrip("."))}))
        except InvalidOperation:
            continue
    bonus = _BONUS.search(subject)
    if bonus and int(bonus.group(2)) > 0:
        new, held = int(bonus.group(1)), int(bonus.group(2))
        found.append(("split", {"split_from": new + held, "split_to": held, "kind": "bonus"}))
    face = _FACE_VALUE.search(subject)
    if face and ("split" in subject.lower() or "consolidat" in subject.lower()):
        try:
            ratio = Fraction(Decimal(face.group(1))) / Fraction(Decimal(face.group(2)))
        except (InvalidOperation, ZeroDivisionError):
            ratio = None
        if ratio and ratio != 1:
            found.append(
                (
                    "split",
                    {
                        "split_from": ratio.numerator,
                        "split_to": ratio.denominator,
                        "kind": "face_value",
                    },
                )
            )
    if _RIGHTS.search(subject):
        found.append(("rights", {"kind": "rights"}))
    if _DEMERGER.search(subject):
        found.append(("spinoff", {"kind": "spinoff"}))
    return found


class NseCorporateActions(RelayedSource, CorporateActionsSource):
    """Dividends, bonuses, splits and rights for India coverage companies."""

    kind: ClassVar[BundleKind] = "corporate_actions"

    def normalize(self, capture: RawCapture) -> Sequence[CorporateActionRecord]:
        bundle, isin, hint = read_bundle(capture)
        security = InstrumentRef("", "", hint.exchange_code, hint.trading_symbol, "IN", isin=isin)
        out: dict[str, CorporateActionRecord] = {}
        for row in rows(bundle.responses.get("actions")):
            ex_date = nse_date(row.get("exDate"))
            subject = " ".join(str(row.get("subject") or "").split())
            if ex_date is None or not subject:
                continue
            for action_type, fields in actions_in(subject):
                kind = fields.pop("kind", action_type)
                key = f"{kind}:{ex_date.isoformat()}"
                if action_type == "dividend":
                    key = f"{key}:{fields['cash_amount']}"
                out[key] = CorporateActionRecord(
                    security=security,
                    action_key=key,
                    action_type=action_type,  # pyright: ignore[reportArgumentType]
                    ex_date=ex_date,
                    observed_at=bundle.fetched_at,
                    record_date=nse_date(row.get("recDate")),
                    currency="INR" if action_type == "dividend" else None,
                    notes=subject,
                    **fields,
                )
        return [out[key] for key in sorted(out)]


__all__ = ["NseCorporateActions", "NseShareholding", "actions_in"]
