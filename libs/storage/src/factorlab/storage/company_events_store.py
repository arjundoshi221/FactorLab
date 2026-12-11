"""Point-in-time reads of shareholding patterns and corporate actions (F-056).

Shareholding rows key on the exchange's dissemination time, so "as known at T" is, per
period end and category, the newest row with ``observed_at <= T`` (a revised filing
replaces the original from its own dissemination on). Corporate actions carry no
announcement time, so they are filtered on ``as_of_time``, when FactorLab first learned
them. Volumes are per issuer and small, so rows are reduced here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

SHAREHOLDING_SQL = (
    "SELECT period_end, category, percent, revised, observed_at, source "
    "FROM fundamentals.shareholding_patterns FINAL "
    "WHERE entity_id = {entity:UUID} AND observed_at <= {as_of:DateTime64(3, 'UTC')} "
    "ORDER BY observed_at"
)
CORPORATE_ACTIONS_SQL = (
    "SELECT ex_date, action_type, record_date, split_from, split_to, cash_amount, "
    "currency_code, notes, source FROM ref.corporate_actions FINAL "
    "WHERE security_id = {security:UUID} AND as_of_time <= {as_of:DateTime64(3, 'UTC')} "
    "ORDER BY ex_date DESC, action_type"
)


@dataclass(frozen=True, slots=True)
class ShareholdingRow:
    period_end: date
    category: str
    percent: Decimal | None
    revised: bool
    observed_at: datetime
    source: str


@dataclass(frozen=True, slots=True)
class CorporateActionRow:
    ex_date: date
    action_type: str
    record_date: date | None
    split_from: int | None
    split_to: int | None
    cash_amount: Decimal | None
    currency: str | None
    notes: str
    source: str


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8").strip(chr(0))
    return "" if value is None else str(value)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class ClickHouseCompanyEventsReader:
    def __init__(self, client: Any) -> None:
        self.client = client

    def shareholding(self, entity_id: UUID, *, as_of: datetime) -> list[ShareholdingRow]:
        """The pattern as known at ``as_of``: newest row per period end and category."""
        rows = self.client.query(
            SHAREHOLDING_SQL, parameters={"entity": entity_id, "as_of": as_of}
        ).result_rows
        latest: dict[tuple[date, str], ShareholdingRow] = {}
        for period_end, category, percent, revised, observed_at, source in rows:
            row = ShareholdingRow(
                period_end=period_end,
                category=_text(category),
                percent=None if percent is None else Decimal(str(percent)),
                revised=bool(revised),
                observed_at=_utc(observed_at),
                source=_text(source),
            )
            key = (row.period_end, row.category)
            if key not in latest or row.observed_at >= latest[key].observed_at:
                latest[key] = row
        return sorted(latest.values(), key=lambda r: (r.period_end, r.category), reverse=True)

    def corporate_actions(self, security_id: UUID, *, as_of: datetime) -> list[CorporateActionRow]:
        """Actions on the security known at ``as_of``, newest ex-date first."""
        rows = self.client.query(
            CORPORATE_ACTIONS_SQL, parameters={"security": security_id, "as_of": as_of}
        ).result_rows
        return [
            CorporateActionRow(
                ex_date=ex_date,
                action_type=_text(action_type),
                record_date=record_date,
                split_from=split_from,
                split_to=split_to,
                cash_amount=None if cash is None else Decimal(str(cash)),
                currency=_text(currency) or None,
                notes=_text(notes),
                source=_text(source),
            )
            for (
                ex_date,
                action_type,
                record_date,
                split_from,
                split_to,
                cash,
                currency,
                notes,
                source,
            ) in rows
        ]


__all__ = [
    "ClickHouseCompanyEventsReader",
    "CorporateActionRow",
    "ShareholdingRow",
]
