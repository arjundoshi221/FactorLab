"""The coverage list: which listings fundamentals, research and models run for (F-052).

Every planner (statements, earnings, documents, Claude jobs, valuation runs) asks one
:class:`CoverageReader` for its targets, so growing from holdings + watchlist to the
S&P 100 or the Russell 3000 is a change to ``configs/research/coverage.yaml``, not code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import yaml

# Reasons a listing is covered. ``universe:<id>`` names a ref.universe_membership id.
FIXED_REASONS = frozenset({"holding", "watchlist"})


@dataclass(frozen=True, slots=True)
class CoverageMember:
    listing_id: str
    entity_id: str | None
    symbol: str
    country_code: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CoveragePolicy:
    """Which reasons are active (``configs/research/coverage.yaml``)."""

    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        bad = [
            r
            for r in self.reasons
            if r not in FIXED_REASONS and not (r.startswith("universe:") and len(r) > 9)
        ]
        if bad:
            raise ValueError(f"unknown coverage reasons {bad}")

    @property
    def universes(self) -> tuple[str, ...]:
        return tuple(r.removeprefix("universe:") for r in self.reasons if r.startswith("universe:"))

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> CoveragePolicy:
        return cls(tuple(str(r) for r in raw.get("reasons") or ()))

    @classmethod
    def from_yaml(cls, text: str) -> CoveragePolicy:
        return cls.from_mapping(yaml.safe_load(text) or {})


class CoverageReader(ABC):
    """Capability: the listings currently covered, with why."""

    @abstractmethod
    def members(self, policy: CoveragePolicy) -> Sequence[CoverageMember]:
        """Active members under ``policy``, one per listing, reasons merged."""


def merge_members(rows: Sequence[CoverageMember]) -> list[CoverageMember]:
    """One member per listing; reasons unioned in first-seen order."""
    merged: dict[str, CoverageMember] = {}
    for row in rows:
        current = merged.get(row.listing_id)
        if current is None:
            merged[row.listing_id] = row
            continue
        merged[row.listing_id] = CoverageMember(
            listing_id=row.listing_id,
            entity_id=current.entity_id or row.entity_id,
            symbol=current.symbol or row.symbol,
            country_code=current.country_code or row.country_code,
            reasons=tuple(dict.fromkeys((*current.reasons, *row.reasons))),
        )
    return sorted(merged.values(), key=lambda m: (m.country_code, m.symbol, m.listing_id))


__all__ = ["FIXED_REASONS", "CoverageMember", "CoveragePolicy", "CoverageReader", "merge_members"]
