"""The read port models and the API use for standardized fundamentals (ADR-0019).

:class:`FundamentalsReader` hides where standardized values live. The ClickHouse
implementation is in the API and in the components that run models; tests use
:class:`InMemoryFundamentalsReader`. Every read is point in time: ``as_of`` returns what
was public then, never a later restatement.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from factorlab.fundamentals.model import Basis, StandardizedFact
from factorlab.fundamentals.standardize import as_of as known_at


@dataclass(frozen=True, slots=True)
class FundamentalsFrame:
    """Standardized values for one entity, one basis, as known at ``as_of``."""

    entity: str
    basis: Basis
    as_of: datetime
    values: tuple[StandardizedFact, ...]

    def periods(self) -> list[date]:
        return sorted({v.period_end for v in self.values})

    def get(self, metric: str, period_end: date) -> StandardizedFact | None:
        return next(
            (v for v in self.values if v.metric == metric and v.period_end == period_end), None
        )

    def series(self, metric: str) -> list[StandardizedFact]:
        return sorted((v for v in self.values if v.metric == metric), key=lambda v: v.period_end)


class FundamentalsReader(ABC):
    """Capability: point-in-time standardized fundamentals for one entity."""

    @abstractmethod
    def history(
        self,
        entity: str,
        *,
        basis: Basis,
        as_of: datetime,
        metrics: Sequence[str] | None = None,
        periods: int | None = None,
    ) -> FundamentalsFrame:
        """Values on ``basis`` known at ``as_of``; the latest ``periods`` period ends."""


class InMemoryFundamentalsReader(FundamentalsReader):
    def __init__(self, history: Sequence[StandardizedFact]) -> None:
        self._history = list(history)

    def history(
        self,
        entity: str,
        *,
        basis: Basis,
        as_of: datetime,
        metrics: Sequence[str] | None = None,
        periods: int | None = None,
    ) -> FundamentalsFrame:
        values = [
            v
            for v in known_at([h for h in self._history if h.entity == entity], as_of)
            if v.basis == basis and (metrics is None or v.metric in metrics)
        ]
        if periods is not None:
            keep = set(sorted({v.period_end for v in values})[-periods:])
            values = [v for v in values if v.period_end in keep]
        return FundamentalsFrame(entity, basis, as_of, tuple(values))


__all__ = ["FundamentalsFrame", "FundamentalsReader", "InMemoryFundamentalsReader"]
