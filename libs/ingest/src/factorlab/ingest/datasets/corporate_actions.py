"""``ref.corporate_actions`` contract: dividends, splits, bonuses and rights (F-056).

A record is one action on one security, identified by its ISIN (``security`` is an
``InstrumentRef`` carrying it). Actions write to the wave-01 ``ref.corporate_actions``
table, keyed by security and ex-date; ``action_key`` is stable per source and action, so
a refetch replaces the row instead of duplicating it.

A bonus issue is stored as the split it is economically: a bonus of ``a:b`` (``a`` new
shares for every ``b`` held) turns ``b`` shares into ``a + b``, so ``split_from = a + b``
and ``split_to = b`` (the table's convention: ``2`` and ``1`` for a 2:1 split). A face
value sub-division from 10 to 2 is ``split_from = 5``, ``split_to = 1``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar, Literal, Protocol, runtime_checkable

from factorlab.ingest.datasets.common import (
    Capabilities,
    FetchUnit,
    InstrumentRef,
    WriteResult,
    require_decimal,
    require_utc,
)
from factorlab.ingest.datasets.fundamentals import CompanyRequest
from factorlab.ingest.provider import Provenance, ProviderStorage, RawCapture

ActionType = Literal["dividend", "split", "rights", "spinoff", "merger", "delisting"]


@dataclass(frozen=True, slots=True)
class CorporateActionRecord:
    """One corporate action as the source states it at ``observed_at`` (its fetch time
    when the source gives no announcement time)."""

    security: InstrumentRef
    action_key: str
    action_type: ActionType
    ex_date: date
    observed_at: datetime
    record_date: date | None = None
    payable_date: date | None = None
    announcement_date: date | None = None
    split_from: int | None = None
    split_to: int | None = None
    cash_amount: Decimal | None = None
    currency: str | None = None
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.action_key:
            raise ValueError("a corporate action needs an action_key")
        if not self.security.isin:
            raise ValueError("a corporate action's security needs an ISIN")
        require_utc("observed_at", self.observed_at)
        require_decimal("cash_amount", self.cash_amount)
        if self.action_type == "split" and not (
            self.split_from and self.split_to and self.split_from > 0 and self.split_to > 0
        ):
            raise ValueError("a split needs positive split_from and split_to")
        if self.action_type == "dividend" and self.cash_amount is None:
            raise ValueError("a dividend needs a cash_amount")
        if self.currency is not None and len(self.currency) != 3:
            raise ValueError(f"currency must be ISO 4217, got {self.currency!r}")


class CorporateActionsSource(ABC):
    """Capability: corporate actions per company. Implementation: ``NseCorporateActions``."""

    provider: ClassVar[str]
    dataset: ClassVar[str] = "ref.corporate_actions"
    capabilities: ClassVar[Capabilities]
    instance: str

    @abstractmethod
    def plan(self, request: CompanyRequest) -> Sequence[FetchUnit]:
        """Split a request into fetch units (pure)."""

    @abstractmethod
    def fetch(self, unit: FetchUnit) -> RawCapture:
        """Fetch one unit (impure: transport, auth, rate limits)."""

    @abstractmethod
    def normalize(self, capture: RawCapture) -> Sequence[CorporateActionRecord]:
        """Captured bytes -> corporate action records (pure, offline)."""


@runtime_checkable
class CorporateActionsSink(ProviderStorage, Protocol):
    def write_corporate_actions(
        self, rows: Sequence[CorporateActionRecord], *, provenance: Provenance
    ) -> WriteResult: ...


__all__ = [
    "ActionType",
    "CorporateActionRecord",
    "CorporateActionsSink",
    "CorporateActionsSource",
]
